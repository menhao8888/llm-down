from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class HttpResult:
    ok: bool
    status: int | None
    latency_ms: int
    body: Any | None
    error: str | None


def _now_stamp() -> str:
    return _dt.datetime.now().strftime("%Y%m%d_%H%M%S")


def _join_url(base_url: str, path: str) -> str:
    base_url = base_url.rstrip("/")
    if not path.startswith("/"):
        path = "/" + path
    return base_url + path


def _read_json_bytes(resp: Any) -> Any:
    raw = resp.read()
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return raw.decode("utf-8", errors="replace")


def http_json(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: Any | None,
    timeout_s: float,
    retries: int,
    retry_backoff_base_s: float,
) -> HttpResult:
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method.upper())
    for k, v in headers.items():
        req.add_header(k, v)
    if payload is not None:
        req.add_header("Content-Type", "application/json")

    attempt = 0
    while True:
        attempt += 1
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                latency_ms = int((time.perf_counter() - start) * 1000)
                body = _read_json_bytes(resp)
                status = getattr(resp, "status", None)
                return HttpResult(ok=True, status=status, latency_ms=latency_ms, body=body, error=None)
        except urllib.error.HTTPError as e:
            latency_ms = int((time.perf_counter() - start) * 1000)
            status = getattr(e, "code", None)
            try:
                body = _read_json_bytes(e)
            except Exception:
                body = None

            retriable = status in (408, 409, 425, 429, 500, 502, 503, 504)
            if attempt <= retries and retriable:
                sleep_s = retry_backoff_base_s * (2 ** (attempt - 1))
                sleep_s = sleep_s * (0.8 + random.random() * 0.4)
                time.sleep(min(sleep_s, 10.0))
                continue
            err_msg = None
            if isinstance(body, dict):
                err_msg = (
                    body.get("error", {}).get("message")
                    if isinstance(body.get("error"), dict)
                    else body.get("message")
                )
            return HttpResult(ok=False, status=status, latency_ms=latency_ms, body=body, error=err_msg or str(e))
        except Exception as e:
            latency_ms = int((time.perf_counter() - start) * 1000)
            if attempt <= retries:
                sleep_s = retry_backoff_base_s * (2 ** (attempt - 1))
                sleep_s = sleep_s * (0.8 + random.random() * 0.4)
                time.sleep(min(sleep_s, 10.0))
                continue
            return HttpResult(ok=False, status=None, latency_ms=latency_ms, body=None, error=str(e))


def extract_models_from_v1_models(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
            out.append(item["id"].strip())
    return out


def extract_models_from_v1beta_models(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    models = payload.get("models")
    if not isinstance(models, list):
        return []
    out: list[str] = []
    for item in models:
        if isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                out.append(name.strip())
    return out


def fetch_models(base_url: str, headers: dict[str, str], timeout_s: float, retries: int) -> tuple[list[str], str]:
    url_v1 = _join_url(base_url, "/v1/models")
    r1 = http_json("GET", url_v1, headers=headers, payload=None, timeout_s=timeout_s, retries=retries, retry_backoff_base_s=0.5)
    models = extract_models_from_v1_models(r1.body) if r1.ok else []
    if models:
        return sorted(set(models)), url_v1

    url_v1b = _join_url(base_url, "/v1beta/models")
    r2 = http_json("GET", url_v1b, headers=headers, payload=None, timeout_s=timeout_s, retries=retries, retry_backoff_base_s=0.5)
    models = extract_models_from_v1beta_models(r2.body) if r2.ok else []
    if models:
        return sorted(set(models)), url_v1b

    err = r1.error or r2.error or "failed to list models"
    raise RuntimeError(f"无法获取模型列表：{err}")


def probe_chat_completions(base_url: str, headers: dict[str, str], model: str, timeout_s: float, retries: int) -> HttpResult:
    url = _join_url(base_url, "/v1/chat/completions")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "temperature": 0,
        "stream": False,
    }
    return http_json("POST", url, headers=headers, payload=payload, timeout_s=timeout_s, retries=retries, retry_backoff_base_s=0.5)


def probe_responses(base_url: str, headers: dict[str, str], model: str, timeout_s: float, retries: int) -> HttpResult:
    url = _join_url(base_url, "/v1/responses")
    payload = {
        "model": model,
        "input": "ping",
        "max_output_tokens": 1,
    }
    return http_json("POST", url, headers=headers, payload=payload, timeout_s=timeout_s, retries=retries, retry_backoff_base_s=0.5)


def probe_embeddings(base_url: str, headers: dict[str, str], model: str, timeout_s: float, retries: int) -> HttpResult:
    url = _join_url(base_url, "/v1/embeddings")
    payload = {
        "model": model,
        "input": "ping",
    }
    return http_json("POST", url, headers=headers, payload=payload, timeout_s=timeout_s, retries=retries, retry_backoff_base_s=0.5)


def _as_bool_env(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    v = v.strip().lower()
    if v in ("1", "true", "yes", "y", "on"):
        return True
    if v in ("0", "false", "no", "n", "off"):
        return False
    return default


def _load_models_from_file(path: str) -> list[str]:
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()
    if not raw.strip():
        return []
    if path.lower().endswith(".json"):
        obj = json.loads(raw)
        if isinstance(obj, list):
            return [str(x).strip() for x in obj if str(x).strip()]
        if isinstance(obj, dict) and isinstance(obj.get("models"), list):
            return [str(x).strip() for x in obj["models"] if str(x).strip()]
        return []
    models: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        models.append(line)
    return models


def _probe_one(
    base_url: str,
    headers: dict[str, str],
    model: str,
    timeout_s: float,
    retries: int,
    methods: list[str],
) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    for m in methods:
        if m == "chat":
            r = probe_chat_completions(base_url, headers, model, timeout_s, retries)
            attempts.append({"method": "chat", "ok": r.ok, "status": r.status, "latency_ms": r.latency_ms, "error": r.error})
            if r.ok:
                return {"model": model, "ok": True, "method": "chat", "status": r.status, "latency_ms": r.latency_ms, "attempts": attempts}
        elif m == "responses":
            r = probe_responses(base_url, headers, model, timeout_s, retries)
            attempts.append({"method": "responses", "ok": r.ok, "status": r.status, "latency_ms": r.latency_ms, "error": r.error})
            if r.ok:
                return {"model": model, "ok": True, "method": "responses", "status": r.status, "latency_ms": r.latency_ms, "attempts": attempts}
        elif m == "embeddings":
            r = probe_embeddings(base_url, headers, model, timeout_s, retries)
            attempts.append({"method": "embeddings", "ok": r.ok, "status": r.status, "latency_ms": r.latency_ms, "error": r.error})
            if r.ok:
                return {"model": model, "ok": True, "method": "embeddings", "status": r.status, "latency_ms": r.latency_ms, "attempts": attempts}
        else:
            attempts.append({"method": m, "ok": False, "status": None, "latency_ms": 0, "error": "unknown method"})
    last = attempts[-1] if attempts else {"status": None, "latency_ms": 0, "error": "no attempts"}
    return {"model": model, "ok": False, "method": None, "status": last.get("status"), "latency_ms": last.get("latency_ms"), "attempts": attempts}


def _write_json(path: str, data: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _write_csv(path: str, rows: list[dict[str, Any]]) -> None:
    fieldnames = ["model", "ok", "method", "status", "latency_ms", "error"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            err = None
            for a in reversed(r.get("attempts") or []):
                if a.get("error"):
                    err = a.get("error")
                    break
            w.writerow(
                {
                    "model": r.get("model"),
                    "ok": bool(r.get("ok")),
                    "method": r.get("method"),
                    "status": r.get("status"),
                    "latency_ms": r.get("latency_ms"),
                    "error": err,
                }
            )


def _parse_methods(s: str) -> list[str]:
    out: list[str] = []
    for part in (s or "").split(","):
        p = part.strip().lower()
        if not p:
            continue
        out.append(p)
    if not out:
        out = ["chat", "responses", "embeddings"]
    return out


def run_probe(
    *,
    base_url: str,
    api_key: str,
    models: list[str] | None = None,
    models_file: str | None = None,
    methods: list[str] | str | None = None,
    concurrency: int = 16,
    timeout_s: float = 25.0,
    retries: int = 1,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    base_url = (base_url or "").strip()
    if not base_url:
        raise ValueError("base_url 不能为空")
    api_key = (api_key or "").strip()
    if not api_key:
        raise ValueError("api_key 不能为空")

    headers = {"Authorization": f"Bearer {api_key}"}
    timeout_s = float(timeout_s)
    retries = max(0, int(retries))
    concurrency = max(1, int(concurrency))

    if methods is None:
        methods_list = ["chat", "responses", "embeddings"]
    elif isinstance(methods, str):
        methods_list = _parse_methods(methods)
    else:
        methods_list = [str(m).strip().lower() for m in methods if str(m).strip()]
        if not methods_list:
            methods_list = ["chat", "responses", "embeddings"]

    source = ""
    resolved_models: list[str] = []
    if models_file and str(models_file).strip():
        resolved_models = _load_models_from_file(str(models_file).strip())
        source = str(models_file).strip()
    elif models is not None:
        resolved_models = [str(m).strip() for m in models if str(m).strip()]
        source = "provided"
    else:
        resolved_models, source = fetch_models(base_url, headers, timeout_s=timeout_s, retries=retries)

    resolved_models = sorted(set([m for m in resolved_models if m]))
    if not resolved_models:
        raise RuntimeError("模型列表为空")

    stamp = _now_stamp()
    started = time.perf_counter()
    planned_total = len(resolved_models)
    results: list[dict[str, Any]] = []
    ok_count = 0

    cancel_event = cancel_event or threading.Event()

    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        it = iter(resolved_models)
        pending: dict[Any, str] = {}
        exhausted = False

        while pending or not exhausted:
            while not exhausted and len(pending) < concurrency and not cancel_event.is_set():
                try:
                    model = next(it)
                except StopIteration:
                    exhausted = True
                    break
                pending[ex.submit(_probe_one, base_url, headers, model, timeout_s, retries, methods_list)] = model

            if not pending:
                break

            done, _ = wait(set(pending.keys()), return_when=FIRST_COMPLETED)
            for fut in done:
                model = pending.pop(fut, None) or "-"
                try:
                    r = fut.result()
                except Exception as e:
                    r = {
                        "model": model,
                        "ok": False,
                        "method": None,
                        "status": None,
                        "latency_ms": 0,
                        "attempts": [
                            {
                                "method": "internal",
                                "ok": False,
                                "status": None,
                                "latency_ms": 0,
                                "error": str(e),
                            }
                        ],
                    }
                results.append(r)
                if r.get("ok"):
                    ok_count += 1
                if progress_cb is not None:
                    progress_cb(r)

            if cancel_event.is_set():
                break

    results.sort(key=lambda x: (not bool(x.get("ok")), str(x.get("model") or "")))
    elapsed_s = time.perf_counter() - started

    payload = {
        "base_url": base_url,
        "models_source": source,
        "methods": methods_list,
        "concurrency": concurrency,
        "timeout_s": timeout_s,
        "retries": retries,
        "started_at": stamp,
        "elapsed_s": round(elapsed_s, 3),
        "total": planned_total,
        "completed": len(results),
        "ok": ok_count,
        "fail": len(results) - ok_count,
        "canceled": bool(cancel_event.is_set()),
        "results": results,
    }
    return payload


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="llm_model_probe.py")
    ap.add_argument("--base-url", default=os.environ.get("LLM_BASE_URL", "").strip() or "http://10.12.16.203:3000")
    ap.add_argument("--api-key", default=os.environ.get("OPENAI_API_KEY", "").strip())
    ap.add_argument("--api-key-env", default="OPENAI_API_KEY")
    ap.add_argument("--models", default="")
    ap.add_argument("--models-file", default="")
    ap.add_argument("--methods", default=os.environ.get("LLM_PROBE_METHODS", "chat,responses,embeddings"))
    ap.add_argument("-j", "--concurrency", type=int, default=int(os.environ.get("LLM_CONCURRENCY", "16")))
    ap.add_argument("--timeout", type=float, default=float(os.environ.get("LLM_TIMEOUT", "25")))
    ap.add_argument("--retries", type=int, default=int(os.environ.get("LLM_RETRIES", "1")))
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    base_url = (args.base_url or "").strip()
    if not base_url:
        print("base url 不能为空", file=sys.stderr)
        return 2

    api_key = (args.api_key or "").strip()
    if not api_key:
        api_key = (os.environ.get(args.api_key_env) or "").strip()
    if not api_key:
        print(f"未提供 API Key。请设置环境变量 {args.api_key_env} 或传入 --api-key", file=sys.stderr)
        return 2

    models: list[str] = []
    source = ""
    if args.models_file.strip():
        models = _load_models_from_file(args.models_file.strip())
        source = args.models_file.strip()
    elif args.models.strip():
        models = [m.strip() for m in args.models.split(",") if m.strip()]
        source = "--models"
    else:
        models = None
        source = ""

    stamp = _now_stamp()
    out_base = args.out.strip() or f"llm_model_probe_{stamp}"
    out_json = out_base if out_base.lower().endswith(".json") else out_base + ".json"
    out_csv = out_base if out_base.lower().endswith(".csv") else out_base + ".csv"

    progress_enabled = _as_bool_env("LLM_PROBE_PROGRESS", True)
    methods_list = _parse_methods(args.methods)
    timeout_s = float(args.timeout)
    retries = max(0, int(args.retries))

    printed_source = source or "自动拉取"
    print(f"Base URL: {base_url}")
    print(f"来源: {printed_source}")
    print(f"并发: {int(args.concurrency)}  超时: {timeout_s}s  重试: {retries}  探测顺序: {','.join(methods_list)}")

    def _progress(r: dict[str, Any]) -> None:
        if not progress_enabled:
            return
        status = "OK" if r.get("ok") else "FAIL"
        used = r.get("method") or "-"
        code = r.get("status")
        ms = r.get("latency_ms")
        print(f"[{status}] {r.get('model')}  method={used}  status={code}  {ms}ms")

    try:
        payload = run_probe(
            base_url=base_url,
            api_key=api_key,
            models=models,
            models_file=args.models_file.strip() or None,
            methods=methods_list,
            concurrency=int(args.concurrency),
            timeout_s=timeout_s,
            retries=retries,
            progress_cb=_progress,
        )
    except Exception as e:
        print(str(e), file=sys.stderr)
        return 2

    _write_json(out_json, payload)
    _write_csv(out_csv, payload["results"])

    print(f"完成: OK={payload['ok']} FAIL={payload['fail']}  耗时={payload['elapsed_s']:.2f}s")
    print(f"结果已保存: {out_json}  {out_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
