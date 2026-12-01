"""Rule-based work-kind router for Ohm-Alnoe (zero model calls).

Scores text against
`route_words.json` and maps the winning kind to the matching agent in
`agents.json`. Returns None on ties or below-threshold scores so the caller
can fall back to the lead agent.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_WORD_PACK_PATH = Path(__file__).resolve().with_name("route_words.json")
DEFAULT_AGENTS_PATH = Path(__file__).resolve().with_name("agents.json")
DEFAULT_CORRECTIONS_PATH = Path(__file__).resolve().with_name("route_corrections.jsonl")

_WORD_RE = re.compile(r"[a-z0-9_.-]+")
_CODE_LOOKING_RE = re.compile(r"(`[^`]+`|'[^']*[();=][^']*'|\b[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*\s*\(|;\s*$|[(){};])", re.I)


def _looks_like_code(text: str) -> bool:
    return bool(_CODE_LOOKING_RE.search(text))


def load_word_pack(path: Optional[Path] = None) -> Dict[str, Any]:
    p = Path(path) if path else DEFAULT_WORD_PACK_PATH
    return json.loads(p.read_text(encoding="utf-8"))


def _agent_for_kind(kind: str, agents: Dict[str, Dict[str, Any]]) -> Optional[str]:
    for aid, info in agents.items():
        if kind in (info.get("good_at") or []):
            return aid
    return None


def route(
    text: str,
    *,
    word_pack_path: Optional[Path] = None,
    agents_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Score `text` against `route_words.json`. Returns {agent, kind, score, reason} or None."""
    clean = (text or "").strip().casefold()
    if not clean:
        return None

    pack = load_word_pack(word_pack_path)
    agents = json.loads((Path(agents_path) if agents_path else DEFAULT_AGENTS_PATH).read_text(encoding="utf-8"))
    threshold = float(pack.get("threshold", 1.2))
    min_margin = float(pack.get("min_margin", 0.8))
    kinds = pack.get("kinds") or {}
    is_code = _looks_like_code(clean)

    scored: List[tuple[float, str, List[str]]] = []
    for kind, spec in kinds.items():
        kws = spec.get("keywords") or {}
        pats = spec.get("patterns") or []
        total = 0.0
        matched: List[str] = []
        for pat in pats:
            label = str(pat.get("label") or "pattern")
            if label == "arithmetic" and is_code:
                continue
            rx = str(pat.get("regex", ""))
            if rx and re.search(rx, clean):
                total += float(pat.get("weight", 1.0))
                matched.append(label)
        for kw, weight in kws.items():
            k = str(kw).casefold()
            if " " in k or k.startswith("."):
                hit = k in clean
            else:
                hit = bool(re.search(rf"(?<![a-z0-9_]){re.escape(k)}(?![a-z0-9_])", clean))
            if hit:
                total += float(weight)
                matched.append(k)
        scored.append((round(total, 4), kind, matched))

    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored:
        return None

    top_score, top_kind, top_hits = scored[0]
    if top_score < threshold:
        return None
    if len(scored) > 1 and (top_score - scored[1][0]) < min_margin:
        return None  # Too close -> let the person tap an agent box

    agent = _agent_for_kind(top_kind, agents)
    if not agent:
        return None

    return {
        "agent": agent,
        "kind": top_kind,
        "kind_label": str((kinds[top_kind] or {}).get("label") or top_kind),
        "score": top_score,
        "reason": f"pack:{top_kind}({','.join(top_hits[:4])})",
    }


def record_correction(
    text: str,
    *,
    routed: Optional[str],
    chosen: str,
    path: Optional[Path] = None,
    ts: Optional[float] = None,
) -> Path:
    """Append a user routing correction to `route_corrections.jsonl`."""
    out_path = Path(path) if path else DEFAULT_CORRECTIONS_PATH
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "text": (text or "").strip(),
        "routed": routed,
        "chosen": chosen,
        "ts": round(float(ts if ts is not None else time.time()), 3),
    }
    with open(out_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    return out_path


def fold_corrections(
    corrections_path: Path = DEFAULT_CORRECTIONS_PATH,
    word_pack_path: Path = DEFAULT_WORD_PACK_PATH,
    agents_path: Path = DEFAULT_AGENTS_PATH,
) -> int:
    """Explicitly fold logged corrections into `route_words.json` (manual run only)."""
    cpath = Path(corrections_path)
    if not cpath.exists():
        return 0
    wpath = Path(word_pack_path)
    pack = load_word_pack(wpath)
    agents = json.loads(Path(agents_path).read_text(encoding="utf-8"))
    kinds = pack.setdefault("kinds", {})

    stopwords = {
        "the", "and", "for", "with", "this", "that", "from", "into", "your",
        "our", "are", "was", "were", "can", "will", "not", "all", "one", "two",
    }
    added = 0
    for line in cpath.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        chosen = rec.get("chosen")
        info = agents.get(chosen) or {}
        good_at = info.get("good_at") or []
        if not good_at:
            continue
        target_kind = good_at[0]
        kw_map = kinds.setdefault(target_kind, {"label": target_kind, "keywords": {}}).setdefault("keywords", {})
        tokens = [t for t in _WORD_RE.findall(str(rec.get("text", "")).lower()) if len(t) >= 4 and t not in stopwords]
        for tok in tokens[:3]:
            if tok not in kw_map:
                kw_map[tok] = 1.1
                added += 1

    if added:
        wpath.write_text(json.dumps(pack, indent=2) + "\n", encoding="utf-8")
    return added
