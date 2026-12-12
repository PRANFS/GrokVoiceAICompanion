"""B0 toolchain probe for Part B (custom 2D characters).

Steps (plan section 4.5, B0):
  1. Connect to the See-Through Space and record its API (S1).
  2. Generate one character image with the B2 prompt template (S2).
  3. Run the B2 image check on it with grok-4.6 (S3).
  4. Decompose the image through the Space into a layered PSD (S4).
  5. List the PSD's layers with psd-tools (S5).

Usage:
  ./venv/Scripts/python.exe scripts/probe_seethrough.py --steps 1,2,3,4,5
  ./venv/Scripts/python.exe scripts/probe_seethrough.py --steps 4

Steps 2, 3 and 4 make live, billed or quota-limited calls. Every step runs
once: a step that is already recorded in scripts/probe_results.json is
refused unless --force is given. There are no retry loops.

Secrets: XAI_API_KEY and HF_TOKEN are read from .env through python-dotenv
and are never printed or written. Every record passes through redact()
before it is written, and no base64 payload is stored.

Results go under the top-level "seethrough" key of scripts/probe_results.json
(another probe writes the "xai" key of the same file). Sanitized records that
are safe to commit go to tests/fixtures/seethrough/. Generated images and the
PSD go to tests/fixtures/local/ (git-ignored).
"""

from __future__ import annotations

import argparse
import base64
import inspect
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

REPO = Path(__file__).resolve().parent.parent
RESULTS_PATH = REPO / "scripts" / "probe_results.json"
LOCAL_DIR = REPO / "tests" / "fixtures" / "local"
COMMITTED_DIR = REPO / "tests" / "fixtures" / "seethrough"
LAYERS_DIR = LOCAL_DIR / "character_layers"
PSD_PATH = LOCAL_DIR / "character.psd"

load_dotenv(REPO / ".env")

XAI_API_KEY = os.getenv("XAI_API_KEY") or ""
HF_TOKEN = os.getenv("HF_TOKEN") or ""
SEETHROUGH_SPACE = os.getenv("SEETHROUGH_SPACE") or "24yearsold/see-through-demo"
XAI_BASE = "https://api.x.ai/v1"

IMAGE_MODEL = "grok-imagine-image-2.0"
CHECK_MODEL = "grok-4.6"
DESCRIPTION = "a shy librarian with silver twin-tails and round glasses"

# B2 image prompt template, copied verbatim from the plan (section 4.5, B2).
PROMPT_TEMPLATE = """Anime-style character illustration of {description}.
Exactly one character, shown from the waist up, facing the viewer directly with the head
straight and centred. The whole head and all of the hair are inside the frame, with empty
space above the head. Both eyes are fully open and looking at the viewer. The mouth is
slightly open in a gentle smile. Both arms hang relaxed at the sides and do not cover the
body. Hair does not cover the eyes, and nothing is in front of the face or body.
Plain flat white background, no scenery, no text, no props.
Clean line art, flat cel shading, even lighting."""

# B2 image check instruction, copied verbatim from the plan (section 4.5, B2).
CHECK_INSTRUCTION = """You check character illustrations before they are split into animation layers.
Reply with only this JSON object, using true or false for each field:
{"single_character": _, "facing_viewer": _, "eyes_open": _, "mouth_open": _,
 "face_unobstructed": _, "plain_background": _, "note": "<the biggest problem in at most 12 words, or empty>"}"""

CHECK_BOOL_KEYS = [
    "single_character",
    "facing_viewer",
    "eyes_open",
    "mouth_open",
    "face_unobstructed",
    "plain_background",
]
CHECK_KEYS = CHECK_BOOL_KEYS + ["note"]

# The 23 layer tags the See-Through V3 model can emit (plan section 4.1).
V3_TAGS = [
    "front hair", "back hair", "headwear", "face", "irides", "eyebrow",
    "eyewhite", "eyelash", "eyewear", "ears", "earwear", "nose", "mouth",
    "neck", "neckwear", "topwear", "handwear", "bottomwear", "legwear",
    "footwear", "tail", "wings", "objects",
]

DECOMPOSE_RESOLUTION = 768
DECOMPOSE_SEED = 42
DECOMPOSE_TBLR_SPLIT = False
DECOMPOSE_TIMEOUT_S = 900
POLL_INTERVAL_S = 2.0

MAGIC = [
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (b"\xff\xd8\xff", "jpg", "image/jpeg"),
]


# --------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------

def log(msg: str) -> None:
    print(redact(msg), flush=True)


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


_B64_RE = re.compile(r"[A-Za-z0-9+/=_-]{400,}")


def redact(value: Any) -> Any:
    """Remove secrets, long base64 runs and local temp paths from a value."""
    if isinstance(value, str):
        s = value
        for secret in (XAI_API_KEY, HF_TOKEN):
            if secret and secret in s:
                s = s.replace(secret, "<redacted>")
        s = re.sub(r"hf_[A-Za-z0-9]{20,}", "<redacted hf token>", s)
        s = re.sub(r"xai-[A-Za-z0-9]{20,}", "<redacted xai key>", s)
        s = _B64_RE.sub(lambda m: f"<{len(m.group(0))} chars omitted>", s)
        tmp = tempfile.gettempdir()
        for prefix in (tmp, tmp.replace("\\", "/")):
            if prefix and prefix in s:
                s = s.replace(prefix, "<TEMP>")
        home = str(Path.home())
        for prefix in (home, home.replace("\\", "/")):
            if prefix and prefix in s:
                s = s.replace(prefix, "<HOME>")
        return s
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


def to_jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if hasattr(value, "value") and hasattr(value, "name"):  # Enum
        return value.value
    return repr(value)


def safe_dumps(obj: Any) -> str:
    text = json.dumps(redact(to_jsonable(obj)), indent=2, ensure_ascii=False)
    for secret in (XAI_API_KEY, HF_TOKEN):
        if secret and secret in text:
            raise RuntimeError("refusing to write: a secret survived redaction")
    return text


def read_results() -> dict:
    if not RESULTS_PATH.exists():
        return {}
    text = RESULTS_PATH.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    return json.loads(text)


def write_step(step_key: str, data: dict) -> None:
    """Merge one step's record into results["seethrough"] with an atomic replace."""
    payload = json.loads(safe_dumps(data))
    last_err: Exception | None = None
    for _ in range(5):  # local file contention only; no network involved
        try:
            results = read_results()
            st = results.setdefault("seethrough", {})
            st[step_key] = payload
            st["updated_at"] = now_iso()
            tmp = RESULTS_PATH.with_name(f"probe_results.json.tmp-{os.getpid()}")
            tmp.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
            os.replace(tmp, RESULTS_PATH)
            return
        except (PermissionError, json.JSONDecodeError) as e:
            last_err = e
            time.sleep(0.5)
    raise RuntimeError(f"could not update {RESULTS_PATH}: {last_err!r}")


def write_committed(name: str, obj: Any) -> Path:
    COMMITTED_DIR.mkdir(parents=True, exist_ok=True)
    path = COMMITTED_DIR / name
    if isinstance(obj, str):
        text = redact(obj)
        for secret in (XAI_API_KEY, HF_TOKEN):
            if secret and secret in text:
                raise RuntimeError("refusing to write: a secret survived redaction")
    else:
        text = safe_dumps(obj) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def step_done(step_key: str) -> bool:
    try:
        rec = read_results().get("seethrough", {}).get(step_key)
    except json.JSONDecodeError:
        return False
    return bool(rec) and rec.get("ran_at") is not None


def detect_image(data: bytes) -> tuple[str, str] | None:
    for magic, ext, mime in MAGIC:
        if data.startswith(magic):
            return ext, mime
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def find_source_image() -> Path | None:
    for ext in ("png", "jpg", "webp"):
        p = LOCAL_DIR / f"character_source.{ext}"
        if p.exists():
            return p
    return None


# --------------------------------------------------------------------------
# Step 1: Space API
# --------------------------------------------------------------------------

def step1() -> dict:
    import gradio_client
    from gradio_client import Client
    from gradio_client.client import Job

    rec: dict[str, Any] = {"ran_at": now_iso(), "space": SEETHROUGH_SPACE,
                           "gradio_client_version": gradio_client.__version__,
                           "hf_token_present": bool(HF_TOKEN)}

    init_params = list(inspect.signature(Client.__init__).parameters)
    token_kw = "token" if "token" in init_params else ("hf_token" if "hf_token" in init_params else None)
    rec["client_init_params"] = init_params
    rec["token_keyword"] = token_kw
    rec["submit_signature"] = str(inspect.signature(Client.submit))
    rec["job_methods"] = {
        m: (str(inspect.signature(getattr(Job, m))) if hasattr(Job, m) else None)
        for m in ("status", "result", "cancel", "done", "outputs")
    }

    kwargs = {token_kw: HF_TOKEN} if (token_kw and HF_TOKEN) else {}
    t0 = time.monotonic()
    try:
        client = Client(SEETHROUGH_SPACE, verbose=False, **kwargs)
    except Exception as e:  # noqa: BLE001  record the exact connect error text
        rec["connect_error"] = {"type": type(e).__name__, "message": str(e)}
        rec["stop_required"] = True
        log(f"S1 FAIL connect: {type(e).__name__}: {e}")
        return rec
    rec["connect_s"] = round(time.monotonic() - t0, 2)
    rec["client_src"] = getattr(client, "src", None)
    rec["protocol"] = getattr(client, "protocol", None)

    api = client.view_api(print_info=False, return_format="dict")
    api_text = client.view_api(print_info=False, return_format="str")
    write_committed("view_api.txt", api_text if isinstance(api_text, str) else str(api_text))
    rec["view_api"] = api

    named = (api or {}).get("named_endpoints", {})
    rec["named_endpoints"] = list(named)
    rec["unnamed_endpoints"] = list((api or {}).get("unnamed_endpoints", {}))
    inf = named.get("/inference")
    rec["inference_exists"] = inf is not None
    if inf is None:
        rec["stop_required"] = True
        log("S1 FAIL: /inference not found. Endpoints: " + ", ".join(named))
        return rec

    params = []
    for p in inf.get("parameters", []):
        params.append({
            "name": p.get("parameter_name"),
            "label": p.get("label"),
            "component": p.get("component"),
            "python_type": (p.get("python_type") or {}).get("type"),
            "has_default": p.get("parameter_has_default"),
            "default": p.get("parameter_default"),
        })
    returns = []
    for r in inf.get("returns", []):
        returns.append({
            "label": r.get("label"),
            "component": r.get("component"),
            "python_type": (r.get("python_type") or {}).get("type"),
        })
    rec["inference_parameters"] = params
    rec["inference_returns"] = returns
    rec["stop_required"] = False
    log(f"S1 OK: endpoints {list(named)}; /inference params "
        + ", ".join(f"{p['name']}:{p['python_type']}={p['default']!r}" for p in params))
    log("S1 returns: " + ", ".join(f"{r['label']}:{r['component']}:{r['python_type']}" for r in returns))
    return rec


# --------------------------------------------------------------------------
# Step 2: candidate image
# --------------------------------------------------------------------------

def step2(template: str, attempt: int, template_change: str | None) -> dict:
    import httpx

    prompt = template.format(description=DESCRIPTION)
    body = {
        "model": IMAGE_MODEL,
        "prompt": prompt,
        "aspect_ratio": "1:1",
        "resolution": "1k",
        "n": 1,
        "response_format": "b64_json",
    }
    rec: dict[str, Any] = {"ran_at": now_iso(), "attempt": attempt, "request": body,
                           "template_change": template_change}
    if not XAI_API_KEY:
        rec["error"] = "XAI_API_KEY missing"
        return rec
    t0 = time.monotonic()
    resp = httpx.post(f"{XAI_BASE}/images/generations",
                      headers={"Authorization": f"Bearer {XAI_API_KEY}"},
                      json=body, timeout=180)
    rec["latency_s"] = round(time.monotonic() - t0, 2)
    rec["http_status"] = resp.status_code
    if resp.status_code != 200:
        rec["error_body"] = resp.text[:4000]
        log(f"S2 FAIL HTTP {resp.status_code}: {resp.text[:500]}")
        return rec
    data = resp.json()
    shape = {k: v for k, v in data.items() if k != "data"}
    items = data.get("data") or []
    shape["data"] = [
        {k: (f"<{len(v)} chars base64>" if k == "b64_json" and isinstance(v, str) else v)
         for k, v in item.items()}
        for item in items
    ]
    rec["response_shape"] = shape
    if not items or not items[0].get("b64_json"):
        rec["error"] = "no b64_json in response"
        return rec
    raw = base64.b64decode(items[0]["b64_json"])
    kind = detect_image(raw)
    rec["bytes"] = len(raw)
    rec["magic_hex"] = raw[:12].hex()
    if not kind:
        rec["error"] = "unknown image format"
        return rec
    ext, mime = kind
    rec["format"] = ext
    rec["mime"] = mime

    # Keep an earlier attempt instead of overwriting it.
    for old_ext in ("png", "jpg", "webp"):
        old = LOCAL_DIR / f"character_source.{old_ext}"
        if old.exists():
            old.replace(LOCAL_DIR / f"character_source_attempt{attempt - 1}.{old_ext}")
    out = LOCAL_DIR / f"character_source.{ext}"
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw)
    rec["saved_to"] = str(out.relative_to(REPO)).replace("\\", "/")
    try:
        from PIL import Image
        with Image.open(out) as im:
            rec["width"], rec["height"] = im.size
            rec["pil_mode"] = im.mode
    except Exception as e:  # noqa: BLE001  a PIL failure is recorded, not fatal
        rec["pil_error"] = repr(e)
    log(f"S2 OK: {ext} {rec.get('width')}x{rec.get('height')} {len(raw)} bytes "
        f"in {rec['latency_s']} s -> {rec['saved_to']}")
    return rec


# --------------------------------------------------------------------------
# Step 3: image check
# --------------------------------------------------------------------------

def strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


def extract_output_text(data: dict) -> tuple[str, list[str]]:
    parts: list[str] = []
    types: list[str] = []
    for item in data.get("output") or []:
        types.append(item.get("type"))
        if item.get("type") != "message":
            continue
        for c in item.get("content") or []:
            if c.get("type") == "output_text" and isinstance(c.get("text"), str):
                parts.append(c["text"])
    return "".join(parts), types


def summarize_response(data: dict) -> dict:
    """Response shape without encrypted reasoning content."""
    out = {k: v for k, v in data.items() if k not in ("output",)}
    items = []
    for item in data.get("output") or []:
        d = {}
        for k, v in item.items():
            if k in ("encrypted_content",):
                d[k] = f"<{len(v) if isinstance(v, str) else '?'} chars omitted>"
            else:
                d[k] = v
        items.append(d)
    out["output"] = items
    return out


def step3() -> dict:
    import httpx

    src = find_source_image()
    rec: dict[str, Any] = {"ran_at": now_iso(), "model": CHECK_MODEL,
                           "instruction": CHECK_INSTRUCTION}
    if not src:
        rec["error"] = "no character_source image; run step 2 first"
        return rec
    raw = src.read_bytes()
    _ext, mime = detect_image(raw) or ("png", "image/png")
    rec["image"] = src.name
    data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
    user_item = {"role": "user", "content": [
        {"type": "input_image", "image_url": data_url, "detail": "high"},
        {"type": "input_text", "text": "Check this illustration."},
    ]}
    body = {
        "model": CHECK_MODEL,
        "reasoning": {"effort": "low"},
        "input": [{"role": "system", "content": CHECK_INSTRUCTION}, user_item],
    }
    rec["request_form"] = "system_item"
    headers = {"Authorization": f"Bearer {XAI_API_KEY}"}
    t0 = time.monotonic()
    resp = httpx.post(f"{XAI_BASE}/responses", headers=headers, json=body, timeout=180)
    rec["latency_s"] = round(time.monotonic() - t0, 2)
    rec["http_status"] = resp.status_code
    if resp.status_code == 400:
        rec["first_400_body"] = resp.text[:4000]
        log(f"S3 HTTP 400 with system item: {resp.text[:400]}; trying top-level instructions once")
        body2 = {
            "model": CHECK_MODEL,
            "reasoning": {"effort": "low"},
            "instructions": CHECK_INSTRUCTION,
            "input": [user_item],
        }
        rec["request_form"] = "instructions_field"
        t0 = time.monotonic()
        resp = httpx.post(f"{XAI_BASE}/responses", headers=headers, json=body2, timeout=180)
        rec["latency_s"] = round(time.monotonic() - t0, 2)
        rec["http_status"] = resp.status_code
    if resp.status_code != 200:
        rec["error_body"] = resp.text[:4000]
        log(f"S3 FAIL HTTP {resp.status_code}: {resp.text[:500]}")
        return rec
    data = resp.json()
    rec["response"] = summarize_response(data)
    text, types = extract_output_text(data)
    rec["output_item_types"] = types
    rec["reply_text"] = text
    stripped = strip_fences(text)
    rec["had_code_fence"] = stripped != text.strip()
    try:
        parsed = json.loads(stripped)
        rec["parseable"] = True
    except json.JSONDecodeError as e:
        parsed = None
        rec["parseable"] = False
        rec["parse_error"] = str(e)
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            try:
                json.loads(m.group(0))
                rec["lenient_brace_extract_parseable"] = True
            except json.JSONDecodeError:
                rec["lenient_brace_extract_parseable"] = False
    rec["parsed"] = parsed
    if isinstance(parsed, dict):
        rec["missing_keys"] = [k for k in CHECK_KEYS if k not in parsed]
        rec["non_bool_keys"] = [k for k in CHECK_BOOL_KEYS
                                if k in parsed and not isinstance(parsed[k], bool)]
        rec["extra_keys"] = [k for k in parsed if k not in CHECK_KEYS]
        rec["all_seven_keys"] = not rec["missing_keys"]
        rec["note_is_str"] = isinstance(parsed.get("note"), str)
    else:
        rec["all_seven_keys"] = False
    rec["usage"] = data.get("usage")
    log(f"S3 parseable={rec.get('parseable')} all_seven_keys={rec.get('all_seven_keys')} "
        f"form={rec['request_form']} latency={rec['latency_s']} s reply={text!r}")
    return rec


# --------------------------------------------------------------------------
# Step 4: decomposition
# --------------------------------------------------------------------------

def status_dict(su: Any) -> dict:
    pd = getattr(su, "progress_data", None)
    return {
        "type": getattr(su, "type", None),
        "code": getattr(getattr(su, "code", None), "value", None),
        "rank": getattr(su, "rank", None),
        "queue_size": getattr(su, "queue_size", None),
        "eta": getattr(su, "eta", None),
        "success": getattr(su, "success", None),
        "progress_data": [
            {"index": u.index, "length": u.length, "unit": u.unit,
             "progress": u.progress, "desc": u.desc}
            for u in pd
        ] if pd else pd,
        "log": list(su.log) if getattr(su, "log", None) else None,
    }


def describe_value(v: Any, depth: int = 0) -> Any:
    """Shape of a result value: types and lengths, file paths but not contents."""
    if isinstance(v, str):
        d: dict[str, Any] = {"type": "str", "value": v}
        p = Path(v)
        try:
            if len(v) < 1024 and p.exists() and p.is_file():
                d["is_file"] = True
                d["suffix"] = p.suffix
                d["size_bytes"] = p.stat().st_size
        except OSError:
            pass
        return d
    if isinstance(v, dict):
        if depth > 3:
            return {"type": "dict", "keys": list(v)}
        return {"type": "dict", "items": {k: describe_value(x, depth + 1) for k, x in v.items()}}
    if isinstance(v, (list, tuple)):
        head = [describe_value(x, depth + 1) for x in list(v)[:3]] if depth <= 3 else []
        return {"type": type(v).__name__, "len": len(v), "first_items": head}
    return {"type": type(v).__name__, "repr": repr(v)[:300]}


QUOTA_PATTERNS = [
    r"quota", r"ZeroGPU", r"GPU", r"\d+\s*s(?:ec(?:onds)?)?\s+(?:requested|left)",
    r"[Uu]nlogged", r"[Ss]ign ?up", r"log ?in", r"PRO", r"exceed",
]


def quota_mentions(texts: list[str]) -> list[str]:
    hits = []
    for t in texts:
        if not t:
            continue
        if any(re.search(p, t) for p in QUOTA_PATTERNS):
            hits.append(t)
    return hits


def step4() -> dict:
    from gradio_client import Client, handle_file

    rec: dict[str, Any] = {"ran_at": now_iso(), "space": SEETHROUGH_SPACE,
                           "hf_token_used": bool(HF_TOKEN)}
    src = find_source_image()
    if not src:
        rec["error"] = "no character_source image; run step 2 first"
        return rec
    s1 = read_results().get("seethrough", {}).get("S1") or {}
    params = s1.get("inference_parameters") or []
    names = [p["name"] for p in params]
    image_param = next((p["name"] for p in params
                        if (p.get("python_type") or "").lower() in ("filepath", "filedata", "dict")
                        or (p.get("component") or "").lower() in ("image", "file")), None)
    missing = [n for n in ("resolution", "seed", "tblr_split") if n not in names]
    if not image_param or missing:
        rec["error"] = f"S1 names do not match: image_param={image_param}, missing={missing}, names={names}"
        log("S4 FAIL " + rec["error"])
        return rec
    kwargs = {image_param: handle_file(str(src)), "resolution": DECOMPOSE_RESOLUTION,
              "seed": DECOMPOSE_SEED, "tblr_split": DECOMPOSE_TBLR_SPLIT}
    rec["request"] = {"api_name": "/inference", image_param: f"handle_file({src.name})",
                      "resolution": DECOMPOSE_RESOLUTION, "seed": DECOMPOSE_SEED,
                      "tblr_split": DECOMPOSE_TBLR_SPLIT}

    t_start = time.monotonic()
    client = Client(SEETHROUGH_SPACE, verbose=False,
                    **({s1.get("token_keyword") or "token": HF_TOKEN} if HF_TOKEN else {}))
    rec["connect_s"] = round(time.monotonic() - t_start, 2)
    t_submit = time.monotonic()
    job = client.submit(api_name="/inference", **kwargs)
    rec["job_type"] = type(job).__name__

    polled: list[dict] = []      # distinct job.status() values, every ~2 s
    updates: list[dict] = []     # every update message the client received
    last_key = None
    first_seen: dict[str, float] = {}
    timed_out = False
    while True:
        t = round(time.monotonic() - t_submit, 1)
        try:
            su = job.status()
            sd = status_dict(su)
        except Exception as e:  # noqa: BLE001  record the status error and keep polling
            sd = {"status_error": f"{type(e).__name__}: {e}"}
        key = json.dumps({k: v for k, v in sd.items()}, sort_keys=True, default=str)
        if key != last_key:
            polled.append({"t_s": t, **sd})
            log(f"S4 status t={t}s {sd}")
            last_key = key
        code = sd.get("code")
        if code and code not in first_seen:
            first_seen[code] = t
        comm = getattr(job, "communicator", None)
        if comm is not None:
            while True:
                try:
                    u = comm.updates.get_nowait()
                except Exception:  # noqa: BLE001  queue empty (exception type depends on gradio_client)
                    break
                if hasattr(u, "code"):
                    ud = status_dict(u)
                else:
                    ud = {"type": getattr(u, "type", "output"),
                          "final": getattr(u, "final", None),
                          "success": getattr(u, "success", None),
                          "outputs_shape": describe_value(getattr(u, "outputs", None))}
                updates.append({"t_s": t, **ud})
                if ud.get("log"):
                    log(f"S4 LOG t={t}s {ud['log']}")
        if job.done():
            break
        if time.monotonic() - t_submit > DECOMPOSE_TIMEOUT_S:
            timed_out = True
            rec["cancel_returned"] = job.cancel()
            break
        time.sleep(POLL_INTERVAL_S)

    rec["polled_status"] = polled
    rec["all_updates"] = updates
    rec["first_seen_s"] = first_seen
    rec["timed_out"] = timed_out
    texts: list[str] = []
    for u in updates:
        if u.get("log"):
            texts.append(" | ".join(str(x) for x in u["log"]))
    result = None
    if not timed_out:
        try:
            result = job.result()
        except Exception as e:  # noqa: BLE001  record the exact job error
            err = {"type": type(e).__name__, "module": type(e).__module__,
                   "message": str(e), "repr": repr(e)}
            for attr in ("title", "message", "duration", "visible"):
                if hasattr(e, attr):
                    err["attr_" + attr] = getattr(e, attr)
            rec["error"] = err
            texts.append(str(e))
            log(f"S4 FAIL {type(e).__name__}: {e}")
    rec["total_s"] = round(time.monotonic() - t_start, 1)
    rec["submit_to_done_s"] = round(time.monotonic() - t_submit, 1)
    rec["quota_mentions"] = quota_mentions(texts)
    nums = []
    for t in texts:
        nums += re.findall(r"\d+(?:\.\d+)?\s*(?:s|sec|seconds|min|minutes)\b[^.;|]*", t)
    rec["quota_numbers"] = nums
    if result is None:
        return rec

    rec["result_shape"] = describe_value(result)
    first = result[0] if isinstance(result, (list, tuple)) and result else result
    psd_src = first if isinstance(first, str) else (first.get("path") if isinstance(first, dict) else None)
    if not psd_src or not Path(psd_src).exists():
        rec["error"] = {"type": "bad_output", "message": f"first element is not a file path: {type(first).__name__}"}
        log("S4 FAIL " + rec["error"]["message"])
        return rec
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(psd_src, PSD_PATH)
    head = PSD_PATH.read_bytes()[:26]
    rec["psd"] = {
        "saved_to": str(PSD_PATH.relative_to(REPO)).replace("\\", "/"),
        "source_name": Path(psd_src).name,
        "size_bytes": PSD_PATH.stat().st_size,
        "signature": head[:4].decode("latin-1"),
        "version": int.from_bytes(head[4:6], "big"),
        "channels": int.from_bytes(head[12:14], "big"),
        "height": int.from_bytes(head[14:18], "big"),
        "width": int.from_bytes(head[18:22], "big"),
        "depth": int.from_bytes(head[22:24], "big"),
        "color_mode": int.from_bytes(head[24:26], "big"),
    }
    rec["psd_valid"] = rec["psd"]["signature"] == "8BPS" and rec["psd"]["version"] == 1
    # Gallery captions, if the second element is a gallery.
    if isinstance(result, (list, tuple)) and len(result) > 1 and isinstance(result[1], list):
        caps = []
        for g in result[1]:
            if isinstance(g, dict):
                caps.append(g.get("caption"))
            elif isinstance(g, (list, tuple)) and len(g) > 1:
                caps.append(g[1])
        rec["gallery_captions"] = caps
    log(f"S4 OK in {rec['submit_to_done_s']} s: PSD {rec['psd']['size_bytes']} bytes, "
        f"sig={rec['psd']['signature']} v{rec['psd']['version']} "
        f"{rec['psd']['width']}x{rec['psd']['height']}")
    return rec


# --------------------------------------------------------------------------
# Step 5: layers
# --------------------------------------------------------------------------

def norm_tag(name: str) -> str:
    return re.sub(r"[\s_\-]+", " ", name.strip().lower())


def step5() -> dict:
    from psd_tools import PSDImage

    rec: dict[str, Any] = {"ran_at": now_iso()}
    if not PSD_PATH.exists():
        rec["error"] = "no PSD; run step 4 first"
        return rec
    psd = PSDImage.open(PSD_PATH)
    rec["psd"] = {"width": psd.width, "height": psd.height, "depth": psd.depth,
                  "channels": psd.channels, "color_mode": str(psd.color_mode),
                  "version": psd.version}
    LAYERS_DIR.mkdir(parents=True, exist_ok=True)
    layers = []
    used: set[str] = set()
    for idx, layer in enumerate(psd.descendants()):
        entry = {
            "index": idx,
            "name": layer.name,
            "kind": layer.kind,
            "is_group": layer.is_group(),
            "parent": getattr(layer.parent, "name", None) if layer.parent is not psd else None,
            "bbox": list(layer.bbox),
            "size": list(layer.size),
            "offset": list(layer.offset),
            "visible": layer.visible,
            "opacity": layer.opacity,
            "blend_mode": str(layer.blend_mode),
        }
        if not layer.is_group() and layer.size[0] > 0 and layer.size[1] > 0:
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", layer.name) or f"layer{idx}"
            if safe in used:
                safe = f"{safe}_{idx}"
            used.add(safe)
            try:
                img = layer.topil()
                if img is None:
                    img = layer.composite()
                out = LAYERS_DIR / f"{safe}.png"
                img.save(out)
                entry["png"] = out.name
                entry["png_mode"] = img.mode
            except Exception as e:  # noqa: BLE001  record the layer dump error, keep going
                entry["dump_error"] = repr(e)
        layers.append(entry)
    try:
        psd.composite().save(LAYERS_DIR / "_composite.png")
        rec["composite_png"] = "_composite.png"
    except Exception as e:  # noqa: BLE001  a composite failure is recorded, not fatal
        rec["composite_error"] = repr(e)
    rec["layers"] = layers
    names = [norm_tag(l["name"]) for l in layers]
    rec["layer_count"] = len(layers)
    rec["v3_tags_present"] = [t for t in V3_TAGS if t in names]
    rec["v3_tags_absent"] = [t for t in V3_TAGS if t not in names]
    rec["names_not_in_v3_tags"] = sorted({l["name"] for l in layers if norm_tag(l["name"]) not in V3_TAGS})
    write_committed("s5_layers.json", rec)
    log(f"S5 OK: {len(layers)} layers; present={rec['v3_tags_present']}; "
        f"other names={rec['names_not_in_v3_tags']}")
    for l in layers:
        log(f"  {l['index']:>2} {l['name']!r:28} kind={l['kind']:<8} bbox={l['bbox']} "
            f"size={l['size']} visible={l['visible']}")
    return rec


# --------------------------------------------------------------------------

def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001, S110  stdout may not support reconfigure
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--steps", default="1,2,3,4,5", help="comma-separated step numbers")
    ap.add_argument("--force", action="store_true",
                    help="rerun a step that is already recorded (paid steps: use deliberately)")
    ap.add_argument("--template-file", help="step 2: use this prompt template instead of the B2 one")
    ap.add_argument("--template-change", help="step 2: describe the wording change (recorded)")
    args = ap.parse_args()
    steps = [int(s) for s in args.steps.split(",") if s.strip()]

    for n in steps:
        key = f"S{n}"
        if n not in (1, 2, 3, 4, 5):
            log(f"unknown step {n}")
            return 2
        if step_done(key) and not args.force:
            log(f"{key} already recorded; refusing to rerun without --force")
            continue
        log(f"--- step {n} ---")
        if n == 1:
            rec = step1()
        elif n == 2:
            template = PROMPT_TEMPLATE
            attempt = 1
            if args.template_file:
                template = Path(args.template_file).read_text(encoding="utf-8").strip("\n")
                prev = read_results().get("seethrough", {}).get("S2") or {}
                attempt = int(prev.get("attempt") or 1) + 1
                if prev:
                    write_step("S2_attempt1", prev)
            rec = step2(template, attempt, args.template_change)
            if args.template_file:
                rec["template"] = template
        elif n == 3:
            rec = step3()
        elif n == 4:
            rec = step4()
            write_committed("s4_run.json", rec)
        else:
            rec = step5()
        write_step(key, rec)
        if n in (2, 3):
            write_committed(f"s{n}_record.json", rec)
        if n == 1 and rec.get("stop_required"):
            log("STOP: /inference is not available; Part B must stop (plan B0 S1).")
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
