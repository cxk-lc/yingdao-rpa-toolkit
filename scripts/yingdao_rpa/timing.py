"""每条命令独立的计时器，只保存数字，传输耗时不含鉴权和退避。"""
from contextlib import contextmanager, nullcontext
from datetime import datetime
import time

HTTP_STAGES = {
    "/oapi/token/v2/token/create": "auth_ms",
    "/oapi/app/open/query/list": "app_lookup_ms",
    "/oapi/rpa/user/v1/list": "account_lookup_ms",
    "/oapi/dispatch/v2/client/query": "robot_check_ms",
    "/oapi/dispatch/v2/job/start": "submit_ms",
    "/oapi/dispatch/v2/job/query": "query_ms",
}


def measure(client, key):
    timer = getattr(client, "timing", None)
    return timer.stage(key) if timer else nullcontext()


def _duration(start, end):
    try:
        delta = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    except (ValueError, TypeError, OverflowError):
        return None
    return round(delta.total_seconds() * 1000) if delta.total_seconds() >= 0 else None


class Timings:
    def __init__(self):
        self.measured: set[str] = set()
        self.values = dict.fromkeys([
            *HTTP_STAGES.values(), "other_http_ms", "config_ms", "prepare_ms",
            "first_query_delay_ms", "poll_sleep_ms", "retry_wait_ms",
            "http_request_count", "poll_count",
        ], 0)

    @contextmanager
    def stage(self, key):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.measured.add(key)
            self.values[key] += (time.perf_counter() - start) * 1000

    def request(self, path):
        self.values["http_request_count"] += 1
        return self.stage(HTTP_STAGES.get(path, "other_http_ms"))

    def merge(self, other):
        self.measured.update(other.measured)
        for key, value in other.values.items():
            self.values[key] += value

    def snapshot(self, payload, *, compact=False):
        data = payload.get("data")
        job = data.get("job") if isinstance(data, dict) else None
        if not isinstance(job, dict):
            job = {}
        values = {
            **{k: round(v, 3) for k, v in self.values.items()},
            "total_ms": payload["elapsed_ms"],
            "robot_queue_ms": _duration(job.get("createTime"), job.get("startTime")),
            "robot_run_ms": _duration(job.get("startTime"), job.get("endTime")),
        }
        if compact:
            keep = self.measured | {"total_ms", "robot_run_ms", "robot_queue_ms",
                                    "http_request_count", "poll_count"}
            return {k: v for k, v in values.items() if k in keep and v is not None}
        return values
