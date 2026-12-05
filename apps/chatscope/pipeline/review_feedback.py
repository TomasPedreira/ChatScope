"""Transactional human labels and honest evaluation metrics, independent of production."""
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import math
import sqlite3


def source_key(source):
    if not isinstance(source, dict) or not source.get("id") or not source.get("kind"):
        raise ValueError("A revisão exige uma fonte identificada.")
    kind = str(source["kind"])
    provider = "twitch" if kind in ("vod", "clip", "live") else kind.removesuffix("_live")
    identity = [provider, str(source["id"])]
    if str(source["kind"]).endswith("_live") or source["kind"] == "live":
        if not source.get("recordingStartedAt"):
            raise ValueError("A revisão de live exige a identidade UTC da gravação.")
        origin = source["recordingStartedAt"]
        if type(origin) not in (int, float) or not math.isfinite(origin):
            raise ValueError("Origem UTC de gravação inválida.")
        identity.append(round(origin * 1000))
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def interval_key(source, candidate):
    start, end = candidate.get("start"), candidate.get("end")
    if any(type(t) not in (int, float) or not math.isfinite(t) for t in (start, end)) or not 0 <= start < end or end-start > 180.001:
        raise ValueError("Intervalo de revisão inválido.")
    return hashlib.sha256(f"{source_key(source)}:{start:.3f}:{end:.3f}".encode()).hexdigest()


def analysis_window_key(source):
    start, end = source.get("start", 0), source.get("end", source.get("duration"))
    return hashlib.sha256(json.dumps([source_key(source), round(float(start), 3), round(float(end), 3) if end is not None else None], sort_keys=True).encode()).hexdigest()


class FeedbackStore:
    def __init__(self, root):
        self.path = Path(root) / "feedback" / "reviews.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS reviews (id TEXT PRIMARY KEY, source_key TEXT NOT NULL, provider TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT NOT NULL, payload TEXT NOT NULL, updated TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS history (event INTEGER PRIMARY KEY, review_id TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS analyses (source_key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS analysis_windows (window_key TEXT PRIMARY KEY, source_key TEXT NOT NULL, payload TEXT NOT NULL)")
            for old_key, old_payload in db.execute("SELECT source_key,payload FROM analyses").fetchall():
                previous = json.loads(old_payload)
                db.execute("INSERT OR IGNORE INTO analysis_windows VALUES (?,?,?)", (analysis_window_key(previous["source"]), old_key, old_payload))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                yield db
        finally:
            db.close()

    def record_analysis(self, source, candidates, profile):
        key = source_key(source)
        payload = {"source": source, "candidates": candidates, "profile": profile}
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO analysis_windows VALUES (?,?,?)", (analysis_window_key(source), key, json.dumps(payload, allow_nan=False)))

    def record(self, source, candidate, decision, reason="", category="unspecified", corrected_range=None):
        if decision not in ("approved", "rejected", "missed") or not isinstance(reason, str) or len(reason) > 2000:
            raise ValueError("Decisão de revisão inválida.")
        if category not in ("selection", "context", "duration", "captions", "production", "duplicate", "unspecified"):
            raise ValueError("Categoria de revisão inválida.")
        if decision == "approved":
            category = "selection"
        if corrected_range is not None:
            if decision!='rejected' or category not in ('context','duration') or not isinstance(corrected_range,dict) or set(corrected_range)!={'start','end'}:
                raise ValueError('A correção de tempos exige uma rejeição por contexto ou duração.')
            interval_key(source,corrected_range)
            if corrected_range['end']>(source.get('duration') or source.get('end') or float('inf'))+.001:
                raise ValueError('O corte corrigido fica fora do vídeo.')
        identity = interval_key(source, candidate)
        if candidate["start"] < source.get("start", 0) - .001 or candidate["end"] > (source.get("end") or source.get("duration") or float("inf")) + .001:
            raise ValueError("A revisão está fora do intervalo analisado.")
        payload = {"id": identity, "source": source, "candidate": candidate, "decision": decision, "reason": reason, "category": category, 'correctedRange':corrected_range,
                   "policyVersion": (candidate.get("scoring") or {}).get("version"), "updatedAt": datetime.now(timezone.utc).isoformat()}
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode()) > 256000:
            raise ValueError("Revisão demasiado extensa.")
        with self.connect() as db:
            previous = db.execute("SELECT payload FROM reviews WHERE id=?", (identity,)).fetchone()
            if previous:
                old = json.loads(previous[0])
                if old["decision"] == decision and old["reason"] == reason and old.get("category", "unspecified") == category and old.get('correctedRange')==corrected_range and (old['candidate'].get('scoring') or {}).get('featureSchema')==(candidate.get('scoring') or {}).get('featureSchema'):
                    return old
            db.execute("INSERT OR REPLACE INTO reviews VALUES (?,?,?,?,?,?,?)", (identity, source_key(source), str(source["kind"]), decision, reason, encoded, payload["updatedAt"]))
            db.execute("INSERT INTO history(review_id,payload,created) VALUES (?,?,?)", (identity, encoded, payload["updatedAt"]))
        return payload

    def metrics(self, source=None):
        where, values = (" WHERE source_key=?", (source_key(source),)) if source else ("", ())
        with self.connect() as db:
            records = [json.loads(row[0]) for row in db.execute("SELECT payload FROM reviews" + where + " ORDER BY updated ASC", values)]
            analyses = [json.loads(row[0]) for row in db.execute("SELECT payload FROM analysis_windows" + where, values)]
            automatic = True
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_settings'").fetchone():
                setting = db.execute("SELECT enabled FROM learning_settings WHERE id=1").fetchone()
                automatic = bool(setting[0]) if setting else True
        counts = {decision: sum(item["decision"] == decision for item in records) for decision in ("approved", "rejected", "missed")}
        reviewed = counts["approved"] + counts["rejected"]
        detected = [c for analysis in analyses for c in analysis["candidates"]]
        unresolved = []
        for label in (r for r in records if r["decision"] == "missed"):
            expected = label["candidate"]
            same_source = [c for a in analyses if source_key(a["source"]) == source_key(label["source"]) for c in a["candidates"]]
            def covered(candidate):
                intersection = max(0, min(candidate["end"], expected["end"]) - max(candidate["start"], expected["start"]))
                return intersection / (expected["end"] - expected["start"]) >= 0.5
            if not any(covered(c) for c in same_source):
                unresolved.append(label)
        positives = [record for record in records if record["decision"] in ("approved", "missed")]
        matched = 0
        for positive in positives:
            expected = positive["candidate"]
            predictions = [candidate for analysis in analyses if source_key(analysis["source"]) == source_key(positive["source"]) for candidate in analysis["candidates"]]
            if any(max(0, min(c["end"], expected["end"]) - max(c["start"], expected["start"])) / (expected["end"] - expected["start"]) >= .5 for c in predictions):
                matched += 1
        return {"counts": counts, "reviewedCandidates": reviewed, "candidateCount": len(detected),
                "scope": "source" if source else "all_sources",
                "approvalRate": counts["approved"] / reviewed if reviewed else None,
                "rejectionRate": counts["rejected"] / reviewed if reviewed else None,
                "falsePositiveReviewProxy": counts["rejected"],
                "falsePositiveRate": None,
                "falsePositiveRateDetail": "FPR requires labeled true negatives; rejected clips are a review proxy, not a measured population FPR.",
                "knownMissedMoments": counts["missed"], "unresolvedMissedMoments": len(unresolved),
                "labeledPositiveCount": len(positives), "matchedLabeledPositiveCount": matched,
                "labeledMomentRecall": matched / len(positives) if positives else None,
                "recallDetail": "Limited to human-labeled positives; not recall over the entire video.",
                "recordCount": len(records),
                "rejectionsByCategory": {category: sum(r["decision"] == "rejected" and r.get("category", "unspecified") == category for r in records) for category in ("selection", "context", "duration", "captions", "production", "duplicate", "unspecified")},
                "recentReviews": [{"id":r["id"],"sourceId":r["source"]["id"],"decision":r["decision"],"start":r["candidate"]["start"],"end":r["candidate"]["end"],"reason":r["reason"]} for r in records[-50:]],
                "calibrationAutomatic": automatic}


def feedback_request(request):
    store = FeedbackStore(request["root"])
    operation = request.get("operation", "metrics")
    if operation.startswith("gallery_"):
        from .review_catalog import gallery_request
        return gallery_request(request, store)
    if operation == "resolve_weights":
        from .review_calibration import WeightCalibrator
        from .boundary_calibration import BoundaryCalibrator
        result=WeightCalibrator(store).resolve(request["source"], request["weights"])
        result['boundaries']=BoundaryCalibrator(store).resolve(request['source'],request.get('boundaries',{}))
        return result
    if operation == "record":
        if request.get('candidates') is not None:
            store.record_analysis(request['source'],request['candidates'],request.get('profile',{}))
        label = store.record(request["source"], request["candidate"], request["decision"], request.get("reason", ""), request.get("category", "unspecified"),request.get('correctedRange'))
        from .review_calibration import safe_evaluate
        from .boundary_calibration import safe_boundary_evaluate
        learning=safe_evaluate(store,request['source']);learning['boundaries']=safe_boundary_evaluate(store,request['source'])
        return {"label": label, "metrics": store.metrics(request["source"]), "learning": learning}
    if operation == "analysis":
        store.record_analysis(request["source"], request["candidates"], request["profile"])
        return store.metrics(request["source"])
    if operation != "metrics":
        raise ValueError("Operação de revisão desconhecida.")
    return store.metrics(request.get("source"))
