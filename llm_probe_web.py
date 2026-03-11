from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sqlite3
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from llm_model_probe import fetch_models, run_probe


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _runtime_base_dir() -> Path:
    if _is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _bundle_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(str(meipass)).resolve()
    return Path(__file__).resolve().parent


_DB_PATH = _runtime_base_dir() / "llm_probe_data.sqlite3"
_CONFIG_PATH = _runtime_base_dir() / "llm_probe_config.json"
_ACTIVE_CANCEL_EVENTS: dict[str, threading.Event] = {}
_ACTIVE_CANCEL_EVENTS_LOCK = threading.Lock()
_SCHED_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()
_SCHED_STATE: dict[str, Any] = {
    "enabled": False,
    "interval_s": 0,
    "next_run_at": None,
    "last_job_id": None,
    "pending_trigger": False,
}


def _log(level: str, msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    with _LOG_LOCK:
        print(f"[{ts}] [{level}] {msg}", flush=True)


def _extract_error(r: dict[str, Any]) -> str:
    for a in reversed(r.get("attempts") or []):
        if a.get("error"):
            return str(a.get("error") or "")
    return ""


def _default_config() -> dict[str, Any]:
    return {
        "base_url": "http://10.12.16.203:3000",
        "api_key": "",
        "api_key_env": "OPENAI_API_KEY",
        "methods": ["chat", "responses", "embeddings"],
        "models": "",
        "concurrency": 32,
        "timeout_s": 10,
        "retries": 1,
        "schedule_enabled": True,
        "schedule_every_min": 10,
    }


def _load_runtime_config() -> dict[str, Any]:
    if not _CONFIG_PATH.exists():
        _CONFIG_PATH.write_text(json.dumps(_default_config(), ensure_ascii=False, indent=2), encoding="utf-8")
        _log("INFO", f"已生成默认配置文件：{_CONFIG_PATH}")
    try:
        cfg = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        raise RuntimeError(f"配置文件解析失败：{e}") from e
    if not isinstance(cfg, dict):
        raise RuntimeError("配置文件格式错误，应为 JSON 对象")
    return cfg


def _resolve_api_key(cfg: dict[str, Any]) -> tuple[str, str]:
    api_key = str(cfg.get("api_key") or "").strip()
    if api_key:
        return api_key, "config"
    api_key_env = str(cfg.get("api_key_env") or "OPENAI_API_KEY").strip() or "OPENAI_API_KEY"
    env_val = (os.environ.get(api_key_env) or "").strip()
    if env_val:
        return env_val, f"env:{api_key_env}"
    if api_key_env.startswith("sk-") or (" " in api_key_env):
        _log("WARN", "检测到 api_key_env 形似 Key 字符串，已按直填 Key 使用")
        return api_key_env, "config(api_key_env)"
    raise RuntimeError(f"未提供 api_key，且环境变量 {api_key_env} 为空")


def _public_from_config(cfg: dict[str, Any]) -> dict[str, Any]:
    methods = _parse_methods(cfg.get("methods"))
    models = _parse_models(cfg.get("models"))
    _, key_source = _resolve_api_key(cfg)
    return {
        "base_url": str(cfg.get("base_url") or "").strip(),
        "methods": methods,
        "concurrency": max(1, _get_int(cfg.get("concurrency"), 16)),
        "timeout_s": float(_get_float(cfg.get("timeout_s"), 25.0)),
        "retries": max(0, _get_int(cfg.get("retries"), 1)),
        "models_mode": "manual" if models else "auto",
        "api_key_source": key_source,
    }


def _db_get_latest_job() -> dict[str, Any] | None:
    con = _db_connect()
    try:
        row = con.execute("SELECT id FROM jobs ORDER BY created_at DESC LIMIT 1").fetchone()
    finally:
        con.close()
    if row is None:
        return None
    return _db_get_job(str(row["id"]))


def _db_connect() -> sqlite3.Connection:
    con = sqlite3.connect(str(_DB_PATH), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def _db_init() -> None:
    con = _db_connect()
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                status TEXT NOT NULL,
                error TEXT,
                total INTEGER NOT NULL DEFAULT 0,
                completed INTEGER NOT NULL DEFAULT 0,
                ok INTEGER NOT NULL DEFAULT 0,
                fail INTEGER NOT NULL DEFAULT 0,
                params_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS job_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                ts REAL NOT NULL,
                model TEXT,
                ok INTEGER NOT NULL,
                status INTEGER,
                method TEXT,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                attempts_json TEXT NOT NULL DEFAULT '[]'
            )
            """
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_job_results_job_id ON job_results(job_id)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_job_results_model_ts ON job_results(model, ts)")
        con.commit()
    finally:
        con.close()


def _db_insert_job(job_id: str, created_at: float, params_public: dict[str, Any]) -> None:
    con = _db_connect()
    try:
        con.execute(
            "INSERT INTO jobs (id, created_at, status, params_json) VALUES (?, ?, ?, ?)",
            (job_id, float(created_at), "queued", json.dumps(params_public, ensure_ascii=False)),
        )
        con.commit()
    finally:
        con.close()


def _db_update_job(job_id: str, **fields: Any) -> None:
    if not fields:
        return
    cols = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k == "params":
            cols.append("params_json = ?")
            vals.append(json.dumps(v if isinstance(v, dict) else {}, ensure_ascii=False))
            continue
        cols.append(f"{k} = ?")
        vals.append(v)
    vals.append(job_id)
    con = _db_connect()
    try:
        con.execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id = ?", vals)
        con.commit()
    finally:
        con.close()


def _db_get_job(job_id: str) -> dict[str, Any] | None:
    con = _db_connect()
    try:
        row = con.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    finally:
        con.close()
    if row is None:
        return None
    try:
        params = json.loads(row["params_json"] or "{}")
    except Exception:
        params = {}
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "status": row["status"],
        "error": row["error"],
        "total": int(row["total"] or 0),
        "completed": int(row["completed"] or 0),
        "ok": int(row["ok"] or 0),
        "fail": int(row["fail"] or 0),
        "params": params,
    }


def _db_insert_result(job_id: str, r: dict[str, Any], ts: float) -> None:
    con = _db_connect()
    try:
        con.execute(
            """
            INSERT INTO job_results (job_id, ts, model, ok, status, method, latency_ms, error, attempts_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                float(ts),
                str(r.get("model") or ""),
                1 if r.get("ok") else 0,
                r.get("status"),
                r.get("method"),
                int(r.get("latency_ms") or 0),
                _extract_error(r),
                json.dumps(r.get("attempts") or [], ensure_ascii=False),
            ),
        )
        con.commit()
    finally:
        con.close()


def _db_list_results(job_id: str) -> list[dict[str, Any]]:
    con = _db_connect()
    try:
        rows = con.execute(
            """
            SELECT model, ok, status, method, latency_ms, error, attempts_json
            FROM job_results
            WHERE job_id = ?
            ORDER BY id ASC
            """,
            (job_id,),
        ).fetchall()
    finally:
        con.close()
    out: list[dict[str, Any]] = []
    for row in rows:
        attempts: list[dict[str, Any]]
        try:
            raw = json.loads(row["attempts_json"] or "[]")
            attempts = raw if isinstance(raw, list) else []
        except Exception:
            attempts = []
        out.append(
            {
                "model": row["model"],
                "ok": bool(row["ok"]),
                "status": row["status"],
                "method": row["method"],
                "latency_ms": int(row["latency_ms"] or 0),
                "attempts": attempts,
            }
        )
    return out


def _db_history_rows(model: str, from_ts: float, to_ts: float) -> list[dict[str, Any]]:
    con = _db_connect()
    try:
        rows = con.execute(
            """
            SELECT ts, ok, latency_ms, status, method, error, job_id
            FROM job_results
            WHERE model = ? AND ts >= ? AND ts <= ?
            ORDER BY ts ASC
            """,
            (model, float(from_ts), float(to_ts)),
        ).fetchall()
    finally:
        con.close()
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "ts": float(row["ts"] or 0),
                "ok": bool(row["ok"]),
                "latency_ms": int(row["latency_ms"] or 0),
                "status": row["status"],
                "method": row["method"],
                "error": row["error"] or "",
                "job_id": row["job_id"] or "",
            }
        )
    return out


def _range_to_seconds_bulk(rng: str) -> tuple[int, int]:
    rng = (rng or "7d").strip().lower()
    if rng == "1h":
        return 3600, 60
    if rng == "6h":
        return 6 * 3600, 72
    if rng == "24h":
        return 24 * 3600, 96
    if rng == "7d":
        return 7 * 24 * 3600, 84
    if rng == "1m":
        return 30 * 24 * 3600, 90
    if rng == "6m":
        return 180 * 24 * 3600, 90
    if rng == "1y":
        return 365 * 24 * 3600, 90
    return 7 * 24 * 3600, 84


def _parse_models_qs(qs: dict[str, list[str]]) -> list[str]:
    raw = qs.get("models") or []
    out: list[str] = []
    for v in raw:
        s = str(v or "")
        if "\n" in s:
            parts = [x.strip() for x in s.splitlines() if x.strip()]
        else:
            parts = [x.strip() for x in s.split(",") if x.strip()]
        out.extend(parts)
    dedup: list[str] = []
    seen = set()
    for m in out:
        if m in seen:
            continue
        seen.add(m)
        dedup.append(m)
    return dedup


def _db_history_patterns(models: list[str], from_ts: float, to_ts: float, bins: int) -> dict[str, str]:
    if not models:
        return {}
    bins = max(1, int(bins))
    step = (float(to_ts) - float(from_ts)) / float(bins)
    if step <= 0:
        return {m: "." * bins for m in models}

    def empty_counts() -> list[list[int]]:
        return [[0, 0] for _ in range(bins)]

    acc: dict[str, list[list[int]]] = {m: empty_counts() for m in models}
    con = _db_connect()
    try:
        chunk = 240
        for i in range(0, len(models), chunk):
            sub = models[i : i + chunk]
            ph = ",".join(["?"] * len(sub))
            rows = con.execute(
                f"""
                SELECT model, CAST((ts - ?)/? AS INT) AS b, SUM(ok) AS okc, COUNT(*) AS total
                FROM job_results
                WHERE ts >= ? AND ts <= ? AND model IN ({ph})
                GROUP BY model, b
                """,
                (float(from_ts), float(step), float(from_ts), float(to_ts), *sub),
            ).fetchall()
            for row in rows:
                model = str(row["model"] or "")
                if model not in acc:
                    continue
                try:
                    b = int(row["b"] or 0)
                except Exception:
                    b = 0
                if b < 0 or b >= bins:
                    continue
                total = int(row["total"] or 0)
                okc = int(row["okc"] or 0)
                acc[model][b][0] += total
                acc[model][b][1] += okc
    finally:
        con.close()

    out: dict[str, str] = {}
    for m, arr in acc.items():
        chars: list[str] = []
        for total, okc in arr:
            if total <= 0:
                chars.append(".")
            else:
                failc = total - okc
                chars.append("g" if okc >= failc else "r")
        out[m] = "".join(chars)
    return out


def _create_job_from_config() -> str:
    cfg = _load_runtime_config()
    base_url = str(cfg.get("base_url") or "").strip()
    if not base_url:
        raise RuntimeError("配置缺少 base_url")

    api_key, key_source = _resolve_api_key(cfg)

    methods = _parse_methods(cfg.get("methods"))
    models = _parse_models(cfg.get("models"))
    concurrency = _get_int(cfg.get("concurrency"), 16)
    timeout_s = _get_float(cfg.get("timeout_s"), 25.0)
    retries = _get_int(cfg.get("retries"), 1)

    params_public = _public_from_config(cfg)
    job_id = _new_job(params_public)
    _log(
        "INFO",
        f"创建任务 {job_id} | mode={params_public.get('models_mode')} | methods={','.join(params_public.get('methods') or [])} | "
        f"concurrency={params_public.get('concurrency')} timeout={params_public.get('timeout_s')}s retries={params_public.get('retries')}",
    )
    t = threading.Thread(
        target=_run_job,
        args=(
            job_id,
            {
                "base_url": base_url,
                "api_key": api_key,
                "api_key_env": "",
                "methods": methods,
                "models": models,
                "concurrency": concurrency,
                "timeout_s": timeout_s,
                "retries": retries,
            },
        ),
        daemon=True,
    )
    _log("INFO", f"任务 {job_id} 鉴权来源：{key_source}")
    t.start()
    return job_id


def _is_any_job_running() -> bool:
    con = _db_connect()
    try:
        row = con.execute(
            "SELECT id FROM jobs WHERE status IN ('queued', 'running', 'canceling') ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    finally:
        con.close()
    return row is not None


def _scheduler_loop() -> None:
    while True:
        try:
            cfg = _load_runtime_config()
            enabled = bool(cfg.get("schedule_enabled", True))
            interval_min = max(1, _get_int(cfg.get("schedule_every_min"), 10))
            interval_s = interval_min * 60
            now = time.time()
            with _SCHED_LOCK:
                _SCHED_STATE["enabled"] = enabled
                _SCHED_STATE["interval_s"] = interval_s
                next_run_at = _SCHED_STATE.get("next_run_at")
                if not isinstance(next_run_at, (int, float)):
                    next_run_at = now + interval_s
                    _SCHED_STATE["next_run_at"] = next_run_at

            if enabled:
                with _SCHED_LOCK:
                    next_run_at = float(_SCHED_STATE.get("next_run_at") or (now + interval_s))

                if now >= next_run_at:
                    try:
                        jid = _create_job_from_config()
                        with _SCHED_LOCK:
                            _SCHED_STATE["last_job_id"] = jid
                            _SCHED_STATE["pending_trigger"] = False
                            _SCHED_STATE["next_run_at"] = time.time() + interval_s
                        _log("INFO", f"定时触发任务（忽略运行中状态）：{jid}")
                    except Exception as e:
                        _log("ERROR", f"定时触发失败：{e}")
                        with _SCHED_LOCK:
                            _SCHED_STATE["next_run_at"] = time.time() + interval_s
            time.sleep(1.0)
        except Exception as e:
            _log("ERROR", f"调度器异常：{e}")
            time.sleep(1.5)


def _range_to_seconds(rng: str) -> tuple[int, int]:
    rng = (rng or "1h").strip().lower()
    if rng == "6h":
        return 6 * 3600, 72
    if rng == "24h":
        return 24 * 3600, 96
    if rng == "1m":
        return 30 * 24 * 3600, 120
    if rng == "6m":
        return 180 * 24 * 3600, 180
    if rng == "1y":
        return 365 * 24 * 3600, 365
    if rng == "7d":
        return 7 * 24 * 3600, 168
    _log("WARN", f"未知可用性范围：{rng!r}，已降级为 1h")
    return 3600, 60


def _set_no_cache_headers(handler: BaseHTTPRequestHandler) -> None:
    handler.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
    handler.send_header("Pragma", "no-cache")
    handler.send_header("Expires", "0")


def _json_response(handler: BaseHTTPRequestHandler, status: int, data: Any) -> None:
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(raw)))
    _set_no_cache_headers(handler)
    handler.end_headers()
    handler.wfile.write(raw)


def _read_json(handler: BaseHTTPRequestHandler) -> Any:
    length = int(handler.headers.get("Content-Length", "0") or "0")
    raw = handler.rfile.read(length) if length > 0 else b""
    if not raw:
        return None
    return json.loads(raw.decode("utf-8"))


def _bad_request(handler: BaseHTTPRequestHandler, msg: str) -> None:
    _json_response(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "error": msg})


def _not_found(handler: BaseHTTPRequestHandler) -> None:
    _json_response(handler, HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})


def _get_static_dir() -> Path:
    return _bundle_dir() / "llm_probe_webui"


def _guess_type(path: Path) -> str:
    t, _ = mimetypes.guess_type(str(path))
    return t or "application/octet-stream"


def _serve_file(handler: BaseHTTPRequestHandler, path: Path) -> None:
    if not path.exists() or not path.is_file():
        _not_found(handler)
        return
    raw = path.read_bytes()
    handler.send_response(HTTPStatus.OK)
    handler.send_header("Content-Type", _guess_type(path))
    handler.send_header("Content-Length", str(len(raw)))
    _set_no_cache_headers(handler)
    handler.end_headers()
    handler.wfile.write(raw)


def _parse_methods(v: Any) -> list[str]:
    if v is None:
        return ["chat", "responses", "embeddings"]
    if isinstance(v, list):
        out = [str(x).strip().lower() for x in v if str(x).strip()]
        return out or ["chat", "responses", "embeddings"]
    s = str(v)
    out: list[str] = []
    for part in s.split(","):
        p = part.strip().lower()
        if p:
            out.append(p)
    return out or ["chat", "responses", "embeddings"]


def _parse_models(v: Any) -> list[str] | None:
    if v is None:
        return None
    if isinstance(v, list):
        out = [str(x).strip() for x in v if str(x).strip()]
        return out or None
    s = str(v).strip()
    if not s:
        return None
    if "\n" in s:
        out: list[str] = []
        for line in s.splitlines():
            line = line.strip()
            if line:
                out.append(line)
        return out or None
    out = [m.strip() for m in s.split(",") if m.strip()]
    return out or None


def _get_int(v: Any, default: int) -> int:
    if v is None:
        return int(default)
    if isinstance(v, bool):
        return int(default)
    s = str(v).strip()
    if s == "":
        return int(default)
    try:
        return int(float(s))
    except Exception:
        return int(default)


def _get_float(v: Any, default: float) -> float:
    if v is None:
        return float(default)
    if isinstance(v, bool):
        return float(default)
    s = str(v).strip()
    if s == "":
        return float(default)
    try:
        return float(s)
    except Exception:
        return float(default)


def _new_job(params_public: dict[str, Any]) -> str:
    jid = uuid.uuid4().hex
    _db_insert_job(jid, time.time(), params_public)
    return jid


def _filter_sort_paginate(
    items: list[dict[str, Any]],
    *,
    q: str,
    only: str,
    sort: str,
    offset: int,
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    qn = (q or "").strip().lower()
    only = (only or "all").strip().lower()
    sort = (sort or "name_asc").strip().lower()
    offset = max(0, int(offset))
    limit = max(1, min(2000, int(limit)))

    def match(r: dict[str, Any]) -> bool:
        if only == "ok" and not r.get("ok"):
            return False
        if only == "fail" and r.get("ok"):
            return False
        if qn:
            m = str(r.get("model") or "").lower()
            e = ""
            for a in reversed(r.get("attempts") or []):
                if a.get("error"):
                    e = str(a.get("error") or "")
                    break
            if qn not in m and qn not in e.lower():
                return False
        return True

    filtered = [r for r in items if match(r)]

    def latency(r: dict[str, Any]) -> int:
        try:
            return int(r.get("latency_ms") or 0)
        except Exception:
            return 0

    if sort == "latency_desc":
        filtered.sort(key=lambda r: (not bool(r.get("ok")), -latency(r), str(r.get("model") or "")))
    elif sort == "latency_asc":
        filtered.sort(key=lambda r: (not bool(r.get("ok")), latency(r), str(r.get("model") or "")))
    elif sort == "status_desc":
        filtered.sort(key=lambda r: (not bool(r.get("ok")), -(int(r.get("status") or 0)), str(r.get("model") or "")))
    else:
        filtered.sort(key=lambda r: (not bool(r.get("ok")), str(r.get("model") or "")))

    total = len(filtered)
    page = filtered[offset : offset + limit]
    return page, total


def _run_job(job_id: str, params: dict[str, Any]) -> None:
    base_url = str(params.get("base_url") or "").strip()
    api_key = str(params.get("api_key") or "").strip()
    api_key_env = str(params.get("api_key_env") or "OPENAI_API_KEY").strip() or "OPENAI_API_KEY"
    if not api_key:
        api_key = (os.environ.get(api_key_env) or "").strip()

    methods = _parse_methods(params.get("methods"))
    models = _parse_models(params.get("models"))
    concurrency = _get_int(params.get("concurrency"), 16)
    timeout_s = _get_float(params.get("timeout_s") if params.get("timeout_s") is not None else params.get("timeout"), 25.0)
    retries = _get_int(params.get("retries"), 1)
    _log("INFO", f"任务开始 {job_id} | base_url={base_url} | concurrency={concurrency} timeout={timeout_s}s retries={retries}")
    cancel_event = threading.Event()
    with _ACTIVE_CANCEL_EVENTS_LOCK:
        _ACTIVE_CANCEL_EVENTS[job_id] = cancel_event
    _db_update_job(
        job_id,
        status="running",
        started_at=time.time(),
        finished_at=None,
        error=None,
        total=0,
        completed=0,
        ok=0,
        fail=0,
    )
    completed = 0
    ok = 0
    fail = 0

    def progress_cb(r: dict[str, Any]) -> None:
        nonlocal completed, ok, fail
        ts = time.time()
        _db_insert_result(job_id, r, ts)
        completed += 1
        if r.get("ok"):
            ok += 1
        else:
            fail += 1
        _log(
            "INFO",
            f"任务进度 {job_id} | {completed} | model={r.get('model')} ok={bool(r.get('ok'))} status={r.get('status')} "
            f"method={r.get('method')} latency={r.get('latency_ms')}ms",
        )
        _db_update_job(job_id, completed=completed, ok=ok, fail=fail)

    try:
        if models is None:
            headers = {"Authorization": f"Bearer {api_key}"}
            m, source = fetch_models(base_url, headers, timeout_s=timeout_s, retries=retries)
            models = m
            _log("INFO", f"任务 {job_id} 自动拉取模型列表完成：{len(models)} 个")
            job_now = _db_get_job(job_id) or {}
            p = dict(job_now.get("params") or {})
            p["models_source"] = source
            _db_update_job(job_id, total=len(models), params=p)
        else:
            _db_update_job(job_id, total=len(models))
            _log("INFO", f"任务 {job_id} 使用手动模型列表：{len(models)} 个")

        payload = run_probe(
            base_url=base_url,
            api_key=api_key,
            models=models,
            methods=methods,
            concurrency=concurrency,
            timeout_s=timeout_s,
            retries=retries,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        final_status = "canceled" if payload.get("canceled") else "done"
        _db_update_job(
            job_id,
            total=int(payload.get("total") or 0),
            completed=completed,
            ok=int(payload.get("ok") or ok),
            fail=int(payload.get("fail") or fail),
            status=final_status,
            finished_at=time.time(),
        )
        _log("INFO", f"任务结束 {job_id} | status={final_status} total={int(payload.get('total') or 0)} ok={int(payload.get('ok') or ok)} fail={int(payload.get('fail') or fail)}")
    except Exception as e:
        _db_update_job(job_id, status="error", error=str(e), finished_at=time.time())
        _log("ERROR", f"任务异常 {job_id} | {e}")
    finally:
        with _ACTIVE_CANCEL_EVENTS_LOCK:
            _ACTIVE_CANCEL_EVENTS.pop(job_id, None)


class Handler(BaseHTTPRequestHandler):
    server_version = "LLMProbeWeb/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        p = urlparse(self.path)
        if p.path.startswith("/api/"):
            self._handle_api_get(p)
            return

        static_dir = _get_static_dir()
        if p.path in ("/", ""):
            _serve_file(self, static_dir / "index.html")
            return

        rel = p.path.lstrip("/")
        if rel.startswith("..") or rel.startswith("/"):
            _not_found(self)
            return
        _serve_file(self, static_dir / rel)

    def do_POST(self) -> None:
        p = urlparse(self.path)
        if p.path.startswith("/api/"):
            self._handle_api_post(p)
            return
        _not_found(self)

    def _handle_api_get(self, p: Any) -> None:
        if p.path == "/api/health":
            _json_response(self, HTTPStatus.OK, {"ok": True})
            return

        if p.path == "/api/scheduler":
            with _SCHED_LOCK:
                state = dict(_SCHED_STATE)
            _json_response(
                self,
                HTTPStatus.OK,
                {
                    "ok": True,
                    "enabled": bool(state.get("enabled")),
                    "interval_s": int(state.get("interval_s") or 0),
                    "next_run_at": state.get("next_run_at"),
                    "last_job_id": state.get("last_job_id"),
                    "pending_trigger": bool(state.get("pending_trigger")),
                },
            )
            return

        if p.path == "/api/jobs/latest/snapshot":
            job = _db_get_latest_job()
            if job is None:
                _json_response(self, HTTPStatus.OK, {"ok": True, "job": None, "items": [], "total_filtered": 0})
                return
            job_id = str(job.get("id") or "")
            qs = parse_qs(p.query or "")
            q = (qs.get("q") or [""])[0]
            only = (qs.get("only") or ["all"])[0]
            sort = (qs.get("sort") or ["name_asc"])[0]
            offset = int((qs.get("offset") or ["0"])[0] or "0")
            limit = int((qs.get("limit") or ["500"])[0] or "500")
            items = _db_list_results(job_id)
            page, total_filtered = _filter_sort_paginate(items, q=q, only=only, sort=sort, offset=offset, limit=limit)
            _json_response(
                self,
                HTTPStatus.OK,
                {
                    "ok": True,
                    "job": job,
                    "items": page,
                    "total_filtered": total_filtered,
                },
            )
            return

        if p.path == "/api/models/history":
            qs = parse_qs(p.query or "")
            model = (qs.get("model") or [""])[0].strip()
            rng = (qs.get("range") or ["1h"])[0].strip().lower()
            if not model:
                _bad_request(self, "model 不能为空")
                return
            span_s, bins = _range_to_seconds(rng)
            to_ts = time.time()
            from_ts = to_ts - span_s
            rows = _db_history_rows(model, from_ts, to_ts)

            buckets: list[dict[str, Any]] = []
            step = span_s / float(bins)
            for i in range(bins):
                t0 = from_ts + i * step
                t1 = from_ts + (i + 1) * step
                buckets.append({"t0": t0, "t1": t1, "total": 0, "ok": 0, "fail": 0})

            ok = 0
            fail = 0
            for r0 in rows:
                ts = float(r0.get("ts") or 0)
                idx = int((ts - from_ts) / step) if step > 0 else 0
                if idx < 0:
                    continue
                if idx >= bins:
                    idx = bins - 1
                buckets[idx]["total"] += 1
                if r0.get("ok"):
                    buckets[idx]["ok"] += 1
                    ok += 1
                else:
                    buckets[idx]["fail"] += 1
                    fail += 1

            _json_response(
                self,
                HTTPStatus.OK,
                {
                    "ok": True,
                    "meta": {
                        "model": model,
                        "range": rng,
                        "from_ts": from_ts,
                        "to_ts": to_ts,
                        "bins": bins,
                        "samples": len(rows),
                        "ok": ok,
                        "fail": fail,
                    },
                    "buckets": buckets,
                },
            )
            return

        if p.path == "/api/models/history_bulk":
            qs = parse_qs(p.query or "")
            rng = (qs.get("range") or ["7d"])[0].strip().lower()
            models = _parse_models_qs(qs)
            if not models:
                _bad_request(self, "models 不能为空")
                return
            models = models[:200]
            span_s, bins = _range_to_seconds_bulk(rng)
            to_ts = time.time()
            from_ts = to_ts - span_s
            series = _db_history_patterns(models, from_ts, to_ts, bins)
            _json_response(
                self,
                HTTPStatus.OK,
                {
                    "ok": True,
                    "meta": {"range": rng, "from_ts": from_ts, "to_ts": to_ts, "bins": bins},
                    "series": series,
                },
            )
            return

        if p.path.startswith("/api/jobs/") and p.path.endswith("/snapshot"):
            parts = [x for x in p.path.split("/") if x]
            if len(parts) != 4:
                _not_found(self)
                return
            job_id = parts[2]
            job = _db_get_job(job_id)
            if job is None:
                _not_found(self)
                return
            qs = parse_qs(p.query or "")
            q = (qs.get("q") or [""])[0]
            only = (qs.get("only") or ["all"])[0]
            sort = (qs.get("sort") or ["name_asc"])[0]
            offset = int((qs.get("offset") or ["0"])[0] or "0")
            limit = int((qs.get("limit") or ["500"])[0] or "500")
            items = _db_list_results(job_id)
            page, total_filtered = _filter_sort_paginate(items, q=q, only=only, sort=sort, offset=offset, limit=limit)
            _json_response(
                self,
                HTTPStatus.OK,
                {
                    "ok": True,
                    "job": job,
                    "items": page,
                    "total_filtered": total_filtered,
                },
            )
            return

        if p.path.startswith("/api/jobs/") and p.path.endswith("/download"):
            parts = [x for x in p.path.split("/") if x]
            if len(parts) != 4:
                _not_found(self)
                return
            job_id = parts[2]
            job = _db_get_job(job_id)
            if job is None:
                _not_found(self)
                return
            qs = parse_qs(p.query or "")
            fmt = (qs.get("format") or ["json"])[0].strip().lower()
            snapshot = job
            items = _db_list_results(job_id)
            if fmt == "csv":
                raw = self._to_csv(items).encode("utf-8")
                name = f"llm_probe_{job_id}.csv"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                self.send_header("Content-Length", str(len(raw)))
                _set_no_cache_headers(self)
                self.end_headers()
                self.wfile.write(raw)
                return
            raw = json.dumps({"job": snapshot, "results": items}, ensure_ascii=False, indent=2).encode("utf-8")
            name = f"llm_probe_{job_id}.json"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(raw)))
            _set_no_cache_headers(self)
            self.end_headers()
            self.wfile.write(raw)
            return

        _not_found(self)

    def _handle_api_post(self, p: Any) -> None:
        if p.path == "/api/run":
            try:
                job_id = _create_job_from_config()
            except Exception as e:
                _bad_request(self, str(e))
                return
            _log("INFO", f"收到手动触发请求，任务已创建：{job_id}")
            with _SCHED_LOCK:
                interval_s = int(_SCHED_STATE.get("interval_s") or 600)
                _SCHED_STATE["last_job_id"] = job_id
                _SCHED_STATE["next_run_at"] = time.time() + interval_s
                _SCHED_STATE["pending_trigger"] = False
            _json_response(self, HTTPStatus.OK, {"ok": True, "job_id": job_id})
            return

        if p.path.startswith("/api/jobs/") and p.path.endswith("/cancel"):
            parts = [x for x in p.path.split("/") if x]
            if len(parts) != 4:
                _not_found(self)
                return
            job_id = parts[2]
            job = _db_get_job(job_id)
            if job is None:
                _not_found(self)
                return
            with _ACTIVE_CANCEL_EVENTS_LOCK:
                ev = _ACTIVE_CANCEL_EVENTS.get(job_id)
            if ev is not None:
                ev.set()
                _log("INFO", f"收到取消请求：{job_id}")
            if job.get("status") in ("queued", "running"):
                _db_update_job(job_id, status="canceling")
            _json_response(self, HTTPStatus.OK, {"ok": True})
            return

        _not_found(self)

    def _to_csv(self, items: list[dict[str, Any]]) -> str:
        rows: list[list[str]] = [["model", "ok", "method", "status", "latency_ms", "error"]]
        for r in items:
            err = ""
            for a in reversed(r.get("attempts") or []):
                if a.get("error"):
                    err = str(a.get("error") or "")
                    break
            rows.append(
                [
                    str(r.get("model") or ""),
                    "true" if r.get("ok") else "false",
                    str(r.get("method") or ""),
                    str(r.get("status") or ""),
                    str(r.get("latency_ms") or ""),
                    err.replace("\r", " ").replace("\n", " ").strip(),
                ]
            )
        out = []
        for row in rows:
            out.append(",".join([self._csv_escape(x) for x in row]))
        return "\n".join(out) + "\n"

    def _csv_escape(self, s: str) -> str:
        if any(ch in s for ch in [",", "\"", "\n", "\r"]):
            return "\"" + s.replace("\"", "\"\"") + "\""
        return s


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="llm_probe_web.py")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8008)
    args = ap.parse_args(argv)

    static_dir = _get_static_dir()
    if not static_dir.exists():
        raise SystemExit(f"找不到前端目录：{static_dir}")
    _log("INFO", f"运行目录：{_runtime_base_dir()}")
    _log("INFO", f"静态资源目录：{static_dir}")
    _log("INFO", f"配置文件：{_CONFIG_PATH}")
    _log("INFO", f"数据库文件：{_DB_PATH}")
    _db_init()
    cfg = _load_runtime_config()
    interval_s = max(1, _get_int(cfg.get("schedule_every_min"), 10)) * 60
    with _SCHED_LOCK:
        _SCHED_STATE["enabled"] = bool(cfg.get("schedule_enabled", True))
        _SCHED_STATE["interval_s"] = interval_s
        _SCHED_STATE["next_run_at"] = time.time() + interval_s
    _log("INFO", f"调度器状态：enabled={bool(cfg.get('schedule_enabled', True))} interval={interval_s}s")
    threading.Thread(target=_scheduler_loop, daemon=True).start()

    httpd = ThreadingHTTPServer((args.host, int(args.port)), Handler)
    _log("INFO", f"Web UI: http://{args.host}:{int(args.port)}/")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as e:
        print(f"启动失败：{e}")
        if _is_frozen():
            try:
                input("按回车退出…")
            except Exception:
                pass
        raise
