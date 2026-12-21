"""Parallel PostgreSQL-backed invoice processing worker pool."""
import json
import logging
import os
import signal
import socket
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import text

from . import db, extraction, filing, pipeline
from .config import cfg
from .models import Document

logging.basicConfig(
    level=logging.INFO,
    format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
)
log = logging.getLogger("accounting.worker")

INSTANCE_ID = socket.gethostname()
WORKER_CONCURRENCY = max(1, int(os.environ.get("WORKER_CONCURRENCY", "2")))
POLL_SECONDS = max(0.15, float(os.environ.get("WORKER_POLL_SECONDS", "0.5")))
STUCK_MINUTES = 10
INBOX_SWEEP_AGE_SECONDS = 12
CA_CERT = "/certs/ca.crt"

_stop_event = threading.Event()


def _handle_sig(_signum, _frame):
    log.info(f"Worker {INSTANCE_ID} received stop signal; draining active jobs...")
    _stop_event.set()


def claim_next_document() -> dict | None:
    """Atomically claim one queued document using PostgreSQL FOR UPDATE SKIP LOCKED."""
    with db.session_scope() as s:
        doc_id = s.execute(
            text(
                "SELECT id FROM documents WHERE status = 'queued' "
                "ORDER BY id ASC FOR UPDATE SKIP LOCKED LIMIT 1"
            )
        ).scalar()
        if not doc_id:
            return None
        doc = s.get(Document, doc_id)
        if not doc:
            return None
        doc.status = "processing"
        s.flush()
        return db.doc_to_dict(doc)


def _call_ollama(payload: dict) -> str:
    url = cfg()["ollama"]["url"].rstrip("/") + "/api/chat"
    with httpx.Client(verify=CA_CERT, timeout=300.0) as client:
        r = client.post(url, json=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"Ollama HTTP {r.status_code}: {r.text[:400]}")
        body = r.json()
    return ((body.get("message") or {}).get("content")) or body.get("response") or ""


def _is_cuda_oom(err_text: str) -> bool:
    low = (err_text or "").lower()
    return "cuda error" in low or "out of memory" in low or "llama-server process no longer running" in low


def _call_ollama_with_retries(
    doc_id: int,
    slot_id: int,
    mode: str,
    doc_text: str,
    images: list[str],
) -> tuple[str, str, str]:
    """Call Ollama up to 3 times, switching to CPU on CUDA OOM. Return (raw_ai, used_label, last_err)."""
    model, _sp, _up, payload = pipeline.build_ollama_request(mode, doc_text, images, force_cpu=False)
    last_err = ""
    raw_ai = ""
    used_cpu_fallback = False

    for attempt in range(3):
        try:
            raw_ai = _call_ollama(payload)
            last_err = ""
            break
        except Exception as exc:  # noqa
            last_err = str(exc)
            if _is_cuda_oom(last_err) and not used_cpu_fallback:
                log.warning(f"[{INSTANCE_ID}:w{slot_id}] doc #{doc_id} CUDA OOM -> retrying with CPU fallback (num_gpu=0)")
                used_cpu_fallback = True
                _, _, _, payload = pipeline.build_ollama_request(mode, doc_text, images, force_cpu=True)
                time.sleep(0.5)
                continue
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue

    used_label = f"{model}:cpu" if used_cpu_fallback else model
    return raw_ai, used_label, last_err


def process_one(doc: dict, slot_id: int):
    doc_id = doc["id"]
    t0 = time.monotonic()
    stored = Path(doc.get("stored_path") or "")
    log.info(f"[{INSTANCE_ID}:w{slot_id}] Claimed doc #{doc_id} ({doc['original_filename']})")

    try:
        mode, doc_text, images = extraction.read_document(stored)
    except extraction.UnreadableDocument as exc:
        log.warning(f"[{INSTANCE_ID}:w{slot_id}] doc #{doc_id} unreadable: {exc}")
        pipeline.mark_failed(doc_id, str(exc), send_alert=True)
        return
    except Exception as exc:  # noqa
        log.exception(f"[{INSTANCE_ID}:w{slot_id}] doc #{doc_id} read error: {exc}")
        pipeline.mark_failed(doc_id, str(exc), send_alert=True)
        return

    db.update_doc(doc_id, mode=mode, raw_text=doc_text)
    raw_ai, used_label, last_err = _call_ollama_with_retries(doc_id, slot_id, mode, doc_text, images)

    if last_err:
        log.error(f"[{INSTANCE_ID}:w{slot_id}] doc #{doc_id} failed after retries: {last_err}")
        pipeline.mark_failed(doc_id, last_err, send_alert=True)
        return

    if mode == "ocr":
        norm_fields, _ = extraction.normalize(extraction.parse_ai_json(raw_ai), doc_text)
        if not norm_fields.get("vendor_name") and norm_fields.get("total") is None:
            log.warning(
                f"[{INSTANCE_ID}:w{slot_id}] doc #{doc_id} OCR extraction incomplete "
                f"(vendor_name & total missing); falling back to Vision"
            )
            try:
                vision_images = extraction.render_images(stored)
                v_raw, v_label, v_err = _call_ollama_with_retries(
                    doc_id, slot_id, "vision", doc_text, vision_images
                )
                if not v_err:
                    mode = "vision"
                    raw_ai = v_raw
                    used_label = v_label
                    db.update_doc(doc_id, mode="vision")
                else:
                    log.warning(f"[{INSTANCE_ID}:w{slot_id}] doc #{doc_id} Vision fallback failed: {v_err}")
            except Exception as exc:  # noqa
                log.warning(f"[{INSTANCE_ID}:w{slot_id}] doc #{doc_id} Vision image render failed: {exc}")

    elapsed = time.monotonic() - t0
    res = pipeline.finalize_extraction(
        doc_id,
        raw_ai,
        elapsed_seconds=elapsed,
        model_used=used_label,
        send_alert=True,
    )
    log.info(
        f"[{INSTANCE_ID}:w{slot_id}] Finished doc #{doc_id} mode={mode} model={used_label} "
        f"status={res['status']} in {res['seconds']}s"
    )


def _housekeeping_loop():
    """Recover timed-out processing jobs and sweep missed input files safely."""
    while not _stop_event.wait(20.0):
        try:
            with db.advisory_lock(8421005):
                cutoff = (datetime.now() - timedelta(minutes=STUCK_MINUTES)).isoformat(timespec="seconds")
                with db.session_scope() as s:
                    stuck = (
                        s.query(Document)
                        .filter(Document.status == "processing", Document.created_at < cutoff)
                        .all()
                    )
                    for d in stuck:
                        log.warning(f"Re-queueing stale processing doc #{d.id}")
                        d.status = "queued"

                if filing.INPUT_ROOT.exists():
                    now_ts = time.time()
                    for p in filing.INPUT_ROOT.rglob("*"):
                        if not p.is_file():
                            continue
                        if p.name.lower() in pipeline.IGNORED_NAMES or p.suffix.lower() in pipeline.IGNORED_SUFFIX:
                            continue
                        if p.name.startswith(("~$", ".")):
                            continue
                        try:
                            st = p.stat()
                            if now_ts - max(st.st_mtime, st.st_ctime) > INBOX_SWEEP_AGE_SECONDS:
                                res = pipeline.enqueue_file(p)
                                if res.get("status") == "queued":
                                    log.info(f"Safety-net enqueued missed inbox file: {p.name} -> doc #{res['doc_id']}")
                        except OSError:
                            pass
        except Exception as exc:  # noqa
            log.warning(f"Housekeeping error: {exc}")


def main():
    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    log.info(f"Starting invoice-worker {INSTANCE_ID} with concurrency={WORKER_CONCURRENCY}")

    hk = threading.Thread(target=_housekeeping_loop, daemon=True)
    hk.start()

    in_flight: dict[Future, int] = {}
    slot_seq = 0
    with ThreadPoolExecutor(max_workers=WORKER_CONCURRENCY) as pool:
        while not _stop_event.is_set():
            # Prune completed futures
            done = [f for f in in_flight if f.done()]
            for f in done:
                in_flight.pop(f, None)
                try:
                    f.result()
                except Exception as exc:  # noqa
                    log.exception(f"Unhandled worker task exception: {exc}")

            while len(in_flight) < WORKER_CONCURRENCY and not _stop_event.is_set():
                doc = claim_next_document()
                if not doc:
                    break
                slot_seq = (slot_seq % WORKER_CONCURRENCY) + 1
                fut = pool.submit(process_one, doc, slot_seq)
                in_flight[fut] = doc["id"]

            _stop_event.wait(POLL_SECONDS if not in_flight else 0.15)

    log.info(f"Worker {INSTANCE_ID} shutdown complete.")


if __name__ == "__main__":
    main()
