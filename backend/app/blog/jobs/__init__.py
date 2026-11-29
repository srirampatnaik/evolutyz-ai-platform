"""Blog generation jobs. Layers (kept apart so Celery can replace the runner later):
  service.py  : create / read / cancel, idempotency, access checks   (HTTP-facing, no model calls)
  executor.py : the business workflow for ONE job                    (no knowledge of how it is scheduled)
  runner.py   : in-process scheduling, bounded concurrency, recovery (implements the JobDispatcher interface)
"""
