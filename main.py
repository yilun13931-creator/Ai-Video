"""MUSE VIDEO 腳本服務。更新文案請見 prompts/README.md。"""
import asyncio
import os
import json
import re
import threading
import requests
import base64
import uvicorn
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException, Depends, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Optional

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="MUSE VIDEO Custom Prompt API - Defapi Version")

class PromptRequest(BaseModel):
    image_url: str
    product_name: str
    gemini_api_key: Optional[str] = None
    action: str = "generate_sora_prompt"
    duration: Optional[int] = None
    request_id: Optional[str] = None

from diagnostic_events import clean_diagnostic, diagnostic_summary
from desktop_access import router, owner_only as verify_token, script_access, provider_key
import script_results
import remote_workbench
app.include_router(router)
app.include_router(remote_workbench.router)
app.mount("/mobile", remote_workbench.static, name="mobile")

# Edit the prompt files independently. Load only the selected duration, before any provider I/O.
_PROMPTS = Path(__file__).resolve().parent / "prompts"


def _read_prompt(duration: int) -> str:
    filename = {8: "8s.txt", 15: "15s.txt"}[duration]
    text = (_PROMPTS / filename).read_text(encoding="utf-8-sig")
    if not text.strip():
        raise ValueError("Empty script prompt")
    return text


@app.exception_handler(RequestValidationError)
async def _redact_generation_errors(request: Request, exc: RequestValidationError):
    if request.url.path == "/api/generate":
        return JSONResponse({"detail": "Invalid script request"}, status_code=422,
                            headers={"Cache-Control": "no-store"})
    return await request_validation_exception_handler(request, exc)


@app.get("/api/script-results/{request_id}")
def script_result(request_id: str, response: Response, token: str = Depends(script_access)):
    response.headers["Cache-Control"] = "no-store"
    if not script_results.valid_id(request_id):
        raise HTTPException(404, "Script result not found")
    try:
        return script_results.read(token, request_id)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Script result unavailable") from None


@app.post("/api/generate")
async def generate_prompt(request: PromptRequest, response: Response, token: str = Depends(script_access)):
    response.headers["Cache-Control"] = "no-store"
    # Keep long provider I/O off the event loop and out of FastAPI's login/lookup worker pool.
    # Commit from the worker itself even if the requesting client has disconnected.
    return await asyncio.to_thread(_submit_generation, request, token)


def _submit_generation(request, token):
    request_id = request.request_id
    if "request_id" in request.model_fields_set and not script_results.valid_id(request_id):
        raise HTTPException(400, "Invalid request ID")
    if request.duration is not None and request.duration not in (8, 15):
        raise HTTPException(status_code=400, detail="duration 只支援 8 或 15")
    provider = provider_key(token, request.gemini_api_key)
    if request_id is None:
        return _generate(request, provider)
    try:
        ticket, prior = script_results.reserve(token, request_id)
        if prior is not None:
            return prior
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Script result unavailable") from None
    try:
        return script_results.finish(ticket, _generate(request, provider))
    except Exception:
        # Reservation is already durable. Never turn a lost write into a fresh paid call.
        return script_results.pending(request_id)


def _generate(request, provider):
    duration = request.duration if request.duration is not None else 15

    product = request.product_name
    img_url = request.image_url
    submitted = False
    rejected = False
    try:
        system_prompt = _read_prompt(duration)
        logger.info("正在下載圖片並轉換為 Base64...")
        img_response = requests.get(img_url, timeout=15)
        img_response.raise_for_status()
        img_base64 = base64.b64encode(img_response.content).decode('utf-8')
        mime_type = img_response.headers.get('Content-Type', 'image/jpeg')
        image_data_url = f"data:{mime_type};base64,{img_base64}"

        final_prompt = (
            f"{system_prompt}\n\n"
            f"現在，請根據這張圖片與產品名稱：「{product}」，"
            f"嚴格遵循上述所有規範，生成最終的 Muse Video 2 提示詞與音訊腳本。"
        )

        logger.info("正在呼叫 DEFAPI (meta/muse-glimmer-1.5) 生成專業腳本...")
        defapi_url = "https://api.defapi.org/api/v1/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {provider}"
        }
        payload = {
            "model": "meta/muse-glimmer-1.5",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": final_prompt},
                        {"type": "image_url", "image_url": {"url": image_data_url}}
                    ]
                }
            ],
            "temperature": 0.7
        }

        # No POST retries or redirected POSTs. A timeout or a gateway error can hide acceptance.
        submitted = True
        api_response = requests.post(defapi_url, headers=headers, json=payload,
                                     timeout=(10, 600), allow_redirects=False)
        rejected = api_response.status_code in (400, 401, 403, 404, 405, 413, 415, 422, 429)
        if not 200 <= api_response.status_code < 300:
            raise ValueError("Provider unavailable")

        result_json = api_response.json()
        generated_script = result_json['choices'][0]['message']['content'].strip()
        if not generated_script:
            raise ValueError("DEFAPI 模型回傳了空白結果")
        logger.info(f"腳本生成成功，長度: {len(generated_script)}")
        return {"success": True, "prompt": generated_script, "mode": "render_defapi_vision", "duration": duration}

    except Exception as e:
        logger.error("Script service error %s", type(e).__name__)
        if request.request_id is not None:
            if not submitted or rejected:
                return script_results.failed(request.request_id)
            return script_results.pending(request.request_id)
        return {"success": False, "prompt": "", "error": {"message": "Script generation failed"}}

@app.get("/keep-alive")
def keep_alive():
    import time
    now = time.time()
    return {"status": "alive", "service": "prompt-brain", "time": now}

# ==========================================
# Log 收件端點（2026-12-20 新增，規格：MUSE-Log規格-2026-12-20）
# 各安裝端回傳「摘要事件」累積成決策證據（模式混合比、各階段耗時/成敗、
# 辨識校正量、高風險詞不符）。隱私紅線：不收金鑰/token、完整台詞、
# 商品標題原文、URL 與個資；商品只收雜湊代碼。欄位採白名單驗證，
# 未知欄位剝除、不合格事件丟棄並計數，不影響同批其他事件。
# ==========================================
LOG_DIR = os.environ.get("LOG_DIR", "./log-data")
LOG_RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "90"))
LOG_MAX_EVENTS = 500
LOG_MAX_BODY_BYTES = 1_000_000  # 約 1MB
LOG_EVENT_TYPES = {
    "script_generated", "video_submitted", "video_completed", "video_failed",
    "subtitle_done", "subtitle_flagged", "upload_done", "error",
}
LOG_EVENT_FIELDS = {
    "v", "ts", "event", "mode", "product_ref",
    "duration_sec", "elapsed_ms", "error_class", "details",
}
LOG_DETAILS_STR_FIELDS = {"asr_engine": 40}
LOG_DETAILS_NUM_FIELDS = {
    "chars_raw", "chars_corrected", "high_risk_mismatch_count",
    "burn_sec", "final_size_mb", "dialogue_chars", "prompt_chars",
}
LOG_DETAILS_BOOL_FIELDS = {"loop_applied"}
_log_lock = threading.Lock()

def _clean_log_event(raw):
    """白名單驗證單筆事件；合格回傳清理後的 dict，不合格回傳 None。"""
    if not isinstance(raw, dict):
        return None
    if raw.get("event") == "diagnostic":
        return clean_diagnostic(raw)
    ev = {k: raw[k] for k in LOG_EVENT_FIELDS if k in raw}
    if ev.get("v") != 1 or isinstance(ev.get("v"), bool):
        return None
    ts = ev.get("ts")
    if not isinstance(ts, str) or not ts or len(ts) > 40:
        return None
    if ev.get("event") not in LOG_EVENT_TYPES:
        return None
    if "mode" in ev and ev["mode"] not in (8, 15, None):
        return None
    if "product_ref" in ev:
        ref = ev["product_ref"]
        if not isinstance(ref, str) or len(ref) > 64:
            return None
    for num_field in ("duration_sec", "elapsed_ms"):
        if num_field in ev:
            val = ev[num_field]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or val < 0:
                return None
    if "error_class" in ev:
        ec = ev["error_class"]
        if not isinstance(ec, str) or len(ec) > 60:
            return None
    if "details" in ev:
        details = ev["details"]
        if not isinstance(details, dict):
            return None
        clean = {}
        for key, val in details.items():
            if key in LOG_DETAILS_STR_FIELDS:
                if isinstance(val, str):
                    clean[key] = val[:LOG_DETAILS_STR_FIELDS[key]]
            elif key in LOG_DETAILS_NUM_FIELDS:
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    clean[key] = val
            elif key in LOG_DETAILS_BOOL_FIELDS:
                if isinstance(val, bool):
                    clean[key] = val
            elif key == "mismatched_terms":
                if isinstance(val, list):
                    clean[key] = [t[:20] for t in val if isinstance(t, str)][:10]
            # 其餘子欄位不在白名單：剝除
        ev["details"] = clean
    return ev

def _append_log_lines(lines):
    """Append 事件到今日日檔；每日首次寫入順手清理超過保留天數的舊檔。"""
    os.makedirs(LOG_DIR, exist_ok=True)
    today = date.today()
    marker_path = os.path.join(LOG_DIR, ".pruned-date")
    with _log_lock:
        last_pruned = ""
        try:
            if os.path.exists(marker_path):
                with open(marker_path, encoding="utf-8") as f:
                    last_pruned = f.read().strip()
        except OSError:
            last_pruned = ""
        if last_pruned != today.isoformat():
            cutoff = today - timedelta(days=LOG_RETENTION_DAYS)
            for name in os.listdir(LOG_DIR):
                m = re.fullmatch(r"logs-(\d{4}-\d{2}-\d{2})\.jsonl", name)
                if not m:
                    continue
                try:
                    file_date = date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                if file_date < cutoff:
                    try:
                        os.remove(os.path.join(LOG_DIR, name))
                    except OSError:
                        pass
            try:
                with open(marker_path, "w", encoding="utf-8") as f:
                    f.write(today.isoformat())
            except OSError:
                pass
        path = os.path.join(LOG_DIR, f"logs-{today.isoformat()}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")

@app.post("/api/log")
async def receive_log(request: Request, token: str = Depends(script_access)):
    body = await request.body()
    if len(body) > LOG_MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="請求內容超過上限（約 1MB）")
    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(status_code=400, detail="JSON 格式錯誤")
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise HTTPException(status_code=400, detail="缺少 events 陣列")
    install_id = payload.get("install_id")
    if not isinstance(install_id, str) or not install_id or len(install_id) > 80:
        raise HTTPException(status_code=400, detail="install_id 格式錯誤")
    events = payload["events"]
    if len(events) > LOG_MAX_EVENTS:
        raise HTTPException(status_code=413, detail=f"事件數量超過上限（{LOG_MAX_EVENTS}）")
    accepted = 0
    dropped = 0
    lines = []
    for raw in events:
        cleaned = _clean_log_event(raw)
        if cleaned is None:
            dropped += 1
        else:
            accepted += 1
            # Diagnostics have no device, installation, user or product identifier at rest.
            row = cleaned if cleaned["event"] == "diagnostic" else {"install_id": install_id, **cleaned}
            lines.append(json.dumps(row, ensure_ascii=False))
    if lines:
        _append_log_lines(lines)
    logger.info("Log accepted=%s dropped=%s", accepted, dropped)
    return {"accepted": accepted, "dropped": dropped}

@app.get("/api/log/diagnostics")
def log_diagnostics(days: int = 7, token: str = Depends(verify_token)):
    """Aggregate only. No original event, identity or client data is returned."""
    if not 1 <= days <= 30:
        raise HTTPException(status_code=400, detail="days must be between 1 and 30")
    return diagnostic_summary(LOG_DIR, days)


@app.get("/api/log/stats")
def log_stats(token: str = Depends(verify_token)):
    """Log 落盤概況：每日檔案清單與各檔行數、總筆數（不回傳事件內容）。
    用途：持久性驗收——掛 Volume 並切換 LOG_DIR 後，重新部署再查此端點，
    行數還在即證明資料跨部署保留。"""
    files = []
    total = 0
    if os.path.isdir(LOG_DIR):
        for name in sorted(os.listdir(LOG_DIR)):
            m = re.fullmatch(r"logs-(\d{4}-\d{2}-\d{2})\.jsonl", name)
            if not m:
                continue
            try:
                with open(os.path.join(LOG_DIR, name), "rb") as f:
                    line_count = sum(1 for _ in f)
            except OSError:
                continue
            files.append({"file": name, "date": m.group(1), "lines": line_count})
            total += line_count
    return {"files": files, "total_events": total, "retention_days": LOG_RETENTION_DAYS}

def _prompt_chars_summary(values):
    """prompt_chars 分佈彙總：中位數、p90（nearest-rank）、>3800／>4000
    筆數與占比（分母為有 prompt_chars 的筆數）。只回彙總數字。"""
    n = len(values)
    if n == 0:
        return {
            "measured": 0, "median": None, "p90": None,
            "over_3800_count": 0, "over_3800_pct": 0.0,
            "over_4000_count": 0, "over_4000_pct": 0.0,
        }
    ordered = sorted(values)
    mid = n // 2
    median = ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    p90 = ordered[(90 * n + 99) // 100 - 1]
    over_3800 = sum(1 for v in values if v > 3800)
    over_4000 = sum(1 for v in values if v > 4000)
    return {
        "measured": n,
        "median": median,
        "p90": p90,
        "over_3800_count": over_3800,
        "over_3800_pct": round(over_3800 * 100.0 / n, 2),
        "over_4000_count": over_4000,
        "over_4000_pct": round(over_4000 * 100.0 / n, 2),
    }

@app.get("/api/log/prompt-stats")
def log_prompt_stats(token: str = Depends(verify_token)):
    """提示詞總長判讀彙總（方案 A）：讀取 LOG_DIR 事件日檔，只彙總
    script_generated 事件 details.prompt_chars 的分佈——總筆數、mode=15
    筆數（判讀觸發觀測：滿 100 支 15 秒或 7 天判讀一次）、中位數、p90、
    >3800 與 >4000 的筆數與占比，另附 mode=8 與全體同組數字。
    只讀不寫；回應不含任何事件原文、product_ref、台詞或標題；
    無資料時回傳零值結構。"""
    total = 0
    events_by_mode = {8: 0, 15: 0}
    values_all = []
    values_by_mode = {8: [], 15: []}
    if os.path.isdir(LOG_DIR):
        for name in sorted(os.listdir(LOG_DIR)):
            if not re.fullmatch(r"logs-(\d{4}-\d{2}-\d{2})\.jsonl", name):
                continue
            try:
                f = open(os.path.join(LOG_DIR, name), encoding="utf-8")
            except OSError:
                continue
            with f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(ev, dict) or ev.get("event") != "script_generated":
                        continue
                    total += 1
                    mode = ev.get("mode")
                    if mode in events_by_mode:
                        events_by_mode[mode] += 1
                    details = ev.get("details")
                    pc = details.get("prompt_chars") if isinstance(details, dict) else None
                    if isinstance(pc, (int, float)) and not isinstance(pc, bool):
                        values_all.append(pc)
                        if mode in values_by_mode:
                            values_by_mode[mode].append(pc)

    def _block(events_count, values):
        return {"events": events_count, **_prompt_chars_summary(values)}

    return {
        "total_script_generated": total,
        "all": _block(total, values_all),
        "by_mode": {
            "15": _block(events_by_mode[15], values_by_mode[15]),
            "8": _block(events_by_mode[8], values_by_mode[8]),
        },
        "retention_days": LOG_RETENTION_DAYS,
    }

# ==========================================
# Report 審片回報收件端點（2026-12-21 新增，規格：MUSE-審片功能規格-2026-12-21）
# 審片回報上雲供日後優化模型與提示詞；與 /api/log 分開——log 白名單
# 刻意排除內文的設計不變，本端點的 note 是使用者在回報介面明知送出的內容。
# 標籤登記表為單一真源：固定登記、只可新增、不得改義或回收；未知代碼
# 回 400，讓 PC/腦版本漂移立即浮現。result=pass 為「通過」紀錄，當作
# 日後計算各分類回報率的分母（pass 的 tags 可為空陣列、note 可省略）。
# ==========================================
REPORT_TAGS = {
    "SUB-TEXT", "SUB-TIME", "SUB-SEG",
    "VOX-WRONG", "VOX-GAP", "VOX-TONE", "VOX-BRAND", "VOX-SPEC",
    "VIS-HAND", "VIS-DEFORM", "VIS-GLITCH", "VIS-SCENE",
    "PRD-WRONG", "PRD-COLOR", "PRD-SPEC",
    "PER-ABN", "PER-SWAP", "OTH",
}
REPORT_DIR = os.path.join(LOG_DIR, "reports")
REPORT_NOTE_MAX_CHARS = 500
_report_lock = threading.Lock()

def _append_report_line(line):
    """Append 一筆回報/通過紀錄到今日日檔；每日首次寫入順手清理過期舊檔。"""
    os.makedirs(REPORT_DIR, exist_ok=True)
    today = date.today()
    marker_path = os.path.join(REPORT_DIR, ".pruned-date")
    with _report_lock:
        last_pruned = ""
        try:
            if os.path.exists(marker_path):
                with open(marker_path, encoding="utf-8") as f:
                    last_pruned = f.read().strip()
        except OSError:
            last_pruned = ""
        if last_pruned != today.isoformat():
            cutoff = today - timedelta(days=LOG_RETENTION_DAYS)
            for name in os.listdir(REPORT_DIR):
                m = re.fullmatch(r"reports-(\d{4}-\d{2}-\d{2})\.jsonl", name)
                if not m:
                    continue
                try:
                    file_date = date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                if file_date < cutoff:
                    try:
                        os.remove(os.path.join(REPORT_DIR, name))
                    except OSError:
                        pass
            try:
                with open(marker_path, "w", encoding="utf-8") as f:
                    f.write(today.isoformat())
            except OSError:
                pass
        path = os.path.join(REPORT_DIR, f"reports-{today.isoformat()}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

@app.post("/api/report")
async def receive_report(request: Request, token: str = Depends(script_access)):
    body = await request.body()
    if len(body) > LOG_MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="請求內容超過上限（約 1MB）")
    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(status_code=400, detail="JSON 格式錯誤")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body 須為 JSON 物件")
    result = payload.get("result", "report")
    if result not in ("report", "pass"):
        raise HTTPException(status_code=400, detail="result 須為 report 或 pass")
    product_ref = payload.get("product_ref")
    if not isinstance(product_ref, str) or not product_ref or len(product_ref) > 64:
        raise HTTPException(status_code=400, detail="product_ref 格式錯誤")
    install_id = payload.get("install_id")
    if not isinstance(install_id, str) or not install_id or len(install_id) > 80:
        raise HTTPException(status_code=400, detail="install_id 格式錯誤")
    duration = payload.get("duration")
    if isinstance(duration, bool) or duration not in (8, 15):
        raise HTTPException(status_code=400, detail="duration 須為 8 或 15")
    tags = payload.get("tags")
    if not isinstance(tags, list) or len(tags) > len(REPORT_TAGS):
        raise HTTPException(status_code=400, detail="tags 須為陣列")
    if result == "report" and not tags:
        raise HTTPException(status_code=400, detail="回報須至少選一個標籤")
    unknown = [t for t in tags if t not in REPORT_TAGS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"未知標籤代碼: {', '.join(str(t) for t in unknown)}")
    note = payload.get("note")
    if note is not None:
        if not isinstance(note, str):
            raise HTTPException(status_code=400, detail="note 須為字串")
        if len(note) > REPORT_NOTE_MAX_CHARS:
            raise HTTPException(status_code=400, detail=f"note 超過 {REPORT_NOTE_MAX_CHARS} 字上限")
    app_version = payload.get("app_version")
    if not isinstance(app_version, str) or not app_version or len(app_version) > 40:
        raise HTTPException(status_code=400, detail="app_version 格式錯誤")
    client_ts = payload.get("client_ts")
    if isinstance(client_ts, bool) or not isinstance(client_ts, (int, float)) or client_ts < 0:
        raise HTTPException(status_code=400, detail="client_ts 格式錯誤")
    record = {
        "result": result,
        "product_ref": product_ref,
        "install_id": install_id,
        "duration": duration,
        "tags": tags,
        "note": note or "",
        "app_version": app_version,
        "client_ts": client_ts,
        "received_at": datetime.now(timezone.utc).isoformat(),
    }
    _append_report_line(json.dumps(record, ensure_ascii=False))
    logger.info(f"Report 收件 -> result={result} tags={','.join(tags) or '-'} install {install_id[:8]}…")
    return {"accepted": 1, "result": result}

@app.get("/api/report/stats")
def report_stats(token: str = Depends(verify_token)):
    """審片回報落盤概況：回報/通過總筆數、按標籤/按層/按日計數
    （不回傳回報內容）。pass 筆數為日後計算各分類回報率的分母。"""
    files = []
    total_reports = 0
    total_pass = 0
    by_tag = {}
    by_layer = {}
    by_date = {}
    by_date_pass = {}
    if os.path.isdir(REPORT_DIR):
        for name in sorted(os.listdir(REPORT_DIR)):
            m = re.fullmatch(r"reports-(\d{4}-\d{2}-\d{2})\.jsonl", name)
            if not m:
                continue
            day = m.group(1)
            lines = 0
            try:
                with open(os.path.join(REPORT_DIR, name), encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        lines += 1
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        if rec.get("result") == "pass":
                            total_pass += 1
                            by_date_pass[day] = by_date_pass.get(day, 0) + 1
                        else:
                            total_reports += 1
                            by_date[day] = by_date.get(day, 0) + 1
                            for t in rec.get("tags") or []:
                                if t in REPORT_TAGS:
                                    by_tag[t] = by_tag.get(t, 0) + 1
                                    layer = t.split("-")[0]
                                    by_layer[layer] = by_layer.get(layer, 0) + 1
            except OSError:
                continue
            files.append({"file": name, "date": day, "lines": lines})
    return {
        "files": files,
        "total_reports": total_reports,
        "total_pass": total_pass,
        "by_tag": by_tag,
        "by_layer": by_layer,
        "by_date": by_date,
        "by_date_pass": by_date_pass,
        "retention_days": LOG_RETENTION_DAYS,
    }

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    uvicorn.run(app, host="0.0.0.0", port=port)
