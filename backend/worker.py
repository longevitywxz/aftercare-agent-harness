import argparse
import time
from .config import Settings
from .db import Database
from .infra.queueing import build_queue
from .analysis.runtime import Runtime


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--index-only", action="store_true")
    args = parser.parse_args()
    settings = Settings.from_env()
    db = Database(settings.database_url)
    db.init(settings)
    queue = build_queue(db, settings)
    runtime = Runtime(db, settings, queue)
    try:
        if args.index_only:
            print(
                {
                    "indexed": runtime.search.sync_pending(),
                    "retrievalMode": settings.retrieval_mode,
                    "embeddingMode": settings.embedding_mode,
                }
            )
            return
        last_index = 0
        while True:
            processed = False
            try:
                processed = runtime.tick()
                if (
                    settings.retrieval_mode == "milvus"
                    and time.monotonic() - last_index > 10
                ):
                    last_index = time.monotonic()
                    runtime.search.sync_pending()
            except Exception as exc:
                runtime.heartbeat(type(exc).__name__)
                if not args.serve:
                    raise
            if not args.serve:
                break
            time.sleep(0.2 if processed else 0.5)
    finally:
        queue.close()


if __name__ == "__main__":
    main()
