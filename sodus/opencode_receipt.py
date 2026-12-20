"""Reconcile OpenCode v2 turn metadata. Never load transcript text or infer a vendor bill."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import re
import sqlite3

_FIELDS = ("input_tokens","output_tokens","cache_read","cache_write")


def for_attempt(attempt, *, root=None):
    ref = attempt.get("session_ref") or {}
    sid = ref.get("session_id")
    if (not isinstance(sid,str) or not re.fullmatch(r"ses_[A-Za-z0-9_-]{1,96}",sid)
            or ref.get("continuation") == "unconfirmed" or not ref.get("cwd")):
        return None
    try:
        start = int(attempt["started_at"] * 1000)
        end = int(attempt["ended_at"] * 1000)
        if start <= 0 or end <= start:
            return None
        folder = Path(root) if root is not None else Path.home()/".local"/"share"/"opencode"
        path = folder/"opencode.db"
        if not path.is_file() or path.is_symlink():
            return None
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15)) as conn:
            directory = conn.execute("SELECT directory FROM session_v2 WHERE id=?",(sid,)).fetchone()
            if not directory or Path(directory[0]).resolve()!=Path(ref["cwd"]).resolve():
                return None
            rows = conn.execute("""
                SELECT type,json_extract(data,'$.model.providerID'),json_extract(data,'$.model.id'),
                  json_extract(data,'$.tokens.input'),json_extract(data,'$.tokens.output'),
                  json_extract(data,'$.tokens.reasoning'),json_extract(data,'$.tokens.cache.read'),
                  json_extract(data,'$.tokens.cache.write')
                FROM session_message WHERE session_id=? AND time_created BETWEEN ? AND ?
                  AND type IN ('user','assistant','compaction') ORDER BY seq LIMIT 4097
            """,(sid,start,end)).fetchall()
        if not rows or len(rows)>4096 or rows[0][0]!="user":
            return None
        normal = dict.fromkeys(_FIELDS,0)
        extra = dict.fromkeys(_FIELDS,0)
        models = set()
        for kind,provider,model,inp,out,thinking,read,write in rows[1:]:
            if kind=="user" or any(type(n) is not int or n<0 for n in (inp,out,thinking,read,write)):
                return None
            if not (isinstance(model,str) and isinstance(provider,str)
                    and re.fullmatch(r"[A-Za-z0-9_.-]{1,96}",provider)
                    and re.fullmatch(r"[A-Za-z0-9_.:/+-]{1,160}",model)):
                return None
            models.add(provider+"/"+model)
            total = extra if kind=="compaction" else normal
            for field,n in zip(_FIELDS,(inp,out+thinking,read,write)):
                total[field]+=n
        if len(models)!=1 or not any(normal.values()):
            return None
        combined = {k:normal[k]+extra[k] for k in _FIELDS}
        observed = {k:attempt["usage"].get(k,0) for k in _FIELDS}
        if observed not in (normal,combined):
            return None
        return dict(source="opencode_session_v2",reported_model=models.pop(),turn_tokens=combined,
                    compaction_tokens=extra,usage_scope="turn",stream_tokens=observed)
    except (KeyError,ValueError,TypeError,OSError,OverflowError,RuntimeError,sqlite3.Error):
        return None
