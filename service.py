import os, re, logging
from typing import List
from datetime import datetime

import db
from codes_gsheets import CodesIndexGS

logger = logging.getLogger("service")
TZ_NAME = os.environ.get("TZ", "Asia/Ho_Chi_Minh")

index = CodesIndexGS()
count, _ = index.load()
logger.info("Loaded %s cells from Google Sheets; unique codes: %s", count, len(index.codes))

try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo(TZ_NAME)
except Exception:
    _TZ = None

def fmt_dt(iso_str: str) -> str:
    if not iso_str:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_str)
        if _TZ and dt.tzinfo is None:
            dt = dt.replace(tzinfo=_TZ)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return iso_str

_code_pat = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-/]*")

def extract_codes(text: str) -> List[str]:
    return _code_pat.findall(text or "")[:50]

def stats_text() -> str:
    return f"📊 Số lượng mã đang index: {len(index.codes)}"

def reload_index() -> str:
    c, _ = index.load()
    return f"🔄 Đã tải lại. Số ô đọc được: {c} | Unique: {len(index.codes)}"

def check_codes_text(codes: List[str]) -> str:
    try:
        if index.maybe_reload():
            logger.info("Cache expired; reloaded. Unique: %s", len(index.codes))
    except Exception as e:
        logger.exception("maybe_reload failed: %s", e)
    lines = []
    for code in codes:
        is_known = index.contains(code)
        cnt, last = db.bump(code, is_known=is_known)
        if is_known:
            head = f"✅ {code.upper()} — Sản phẩm chính hãng"
        else:
            head = f"❌ {code.upper()} — Sản phẩm không chính hãng hoặc không phân phối tại đại lý Việt Nam"
        lines.append(f"{head} | Ngày kiểm tra gần nhất: {fmt_dt(last)} | Số lần kiểm tra: {cnt}")
    return "\n".join(lines) if lines else "Xin hãy nhập mã sản phẩm."
