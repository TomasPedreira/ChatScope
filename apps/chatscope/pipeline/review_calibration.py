"""Local, bounded preference fitting with a video held out from training.

Reviews are labels, never labels inferred from production. Boundary/caption failures
cannot change interest weights. This estimates ranking preference, not virality.
"""
import hashlib
import json
import math
from datetime import datetime, timezone

BASE_WEIGHTS = {'heatmap': .10, 'chat': .40, 'transcript': .05, 'audio': .45}
ALGORITHM_VERSION = 3


def scope_key(source):
    kind = source['kind']
    provider = 'twitch' if kind in ('vod', 'clip', 'live') else kind.removesuffix('_live')
    return provider + (':live' if kind == 'live' or kind.endswith('_live') else ':recorded')


def video_key(record):
    # All windows/recordings from one video stay on the same side of the split.
    return str(record['source']['id'])


def features(record):
    result = {}
    scoring = record['candidate'].get('scoring') or {}
    if scoring.get('version') != 2 or scoring.get('featureSchema')!='temporal_window_v1' or scoring.get('learningEligible') is False or (scoring.get('boundaries') or {}).get('version') != 2 or scoring.get('stage')=='prospect':
        return result
    for name, value in (scoring.get('signalScores') or {}).items():
        if name not in BASE_WEIGHTS:
            continue
        c, q, coverage = value.get('calibrated'), value.get('quality'), value.get('coverage')
        if all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in (c, q, coverage)) and q*coverage > 0:
            result[name] = (c, q*coverage)
    return result


def prediction(weights, values):
    total = sum(weights[n]*q for n, (_, q) in values.items())
    if total <= 0:
        return 0., {n: 0. for n in weights}
    score = sum(weights[n]*q*c for n, (c, q) in values.items())/total
    return score, {n: values[n][1]*(values[n][0]-score)/total if n in values else 0. for n in weights}


def pairs(records):
    positives = [r for r in records if r['decision'] == 'approved']
    negatives = [r for r in records if r['decision'] == 'rejected']
    result = []
    for a in positives:
        for b in negatives:
            if video_key(a) != video_key(b):
                continue
            x, y = a['candidate'], b['candidate']
            overlap = max(0, min(x['end'], y['end'])-max(x['start'], y['start']))
            if overlap/min(x['end']-x['start'], y['end']-y['start']) >= .5:
                continue
            result.append((a, b))
    return sorted(result, key=lambda p: hashlib.sha256((p[0]['id']+p[1]['id']).encode()).hexdigest())[:512]


def measure(weights, examples):
    losses, accuracy = [], []
    for a, b in examples:
        delta = prediction(weights, features(a))[0]-prediction(weights, features(b))[0]
        losses.append(math.log1p(math.exp(-6*delta)))
        accuracy.append(1 if delta > 1e-9 else .5 if abs(delta) <= 1e-9 else 0)
    return {'loss': sum(losses)/len(losses), 'accuracy': sum(accuracy)/len(accuracy), 'pairs': len(losses)} if losses else None


def project(values, baseline, names):
    """Projection to a simplex with each active weight within five points of base."""
    mass = sum(baseline[n] for n in names)
    lower = {n: max(.001, baseline[n]-.05) for n in names}
    upper = {n: min(.999, baseline[n]+.05) for n in names}
    lo, hi = -2., 2.
    for _ in range(60):
        shift = (lo+hi)/2
        if sum(min(upper[n], max(lower[n], values[n]-shift)) for n in names) > mass:
            lo = shift
        else:
            hi = shift
    return {**baseline, **{n: min(upper[n], max(lower[n], values[n]-(lo+hi)/2)) for n in names}}


def fit(baseline, training):
    examples = pairs(training)
    names = []
    for name in baseline:
        values = [features(r)[name][0] for r in training if name in features(r) and len(features(r)) >= 2]
        if len(values) >= 8 and max(values)-min(values) > .05:
            names.append(name)
    if len(names) < 2 or not examples:
        return None
    weights = dict(baseline)
    for _ in range(160):
        gradient = {n: 0. for n in names}
        for a, b in examples:
            sa, ga = prediction(weights, features(a))
            sb, gb = prediction(weights, features(b))
            factor = -6/(1+math.exp(6*(sa-sb)))
            for name in names:
                gradient[name] += factor*(ga[name]-gb[name])/len(examples)
        proposed = {n: weights[n]-.025*(gradient[n]+4*(weights[n]-baseline[n])) for n in names}
        weights = project(proposed, baseline, names)
    return weights


class WeightCalibrator:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS learning_settings (id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL)')
            db.execute('INSERT OR IGNORE INTO learning_settings VALUES (1,1)')
            db.execute('CREATE TABLE IF NOT EXISTS calibration_scopes (scope TEXT PRIMARY KEY, active INTEGER, holdout TEXT, evaluated TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS weight_models (version INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, parent INTEGER, weights TEXT NOT NULL, evaluation TEXT NOT NULL, created TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS calibration_events (id INTEGER PRIMARY KEY, scope TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL)')

    def state(self, source):
        scope = scope_key(source)
        with self.store.connect() as db:
            enabled = bool(db.execute('SELECT enabled FROM learning_settings WHERE id=1').fetchone()[0])
            row = db.execute('SELECT active,holdout,evaluated FROM calibration_scopes WHERE scope=?', (scope,)).fetchone()
            model = db.execute('SELECT weights,evaluation,created,parent FROM weight_models WHERE version=?', (row[0],)).fetchone() if row and row[0] else None
        compatible = bool(model and json.loads(model[1]).get('algorithmVersion') == ALGORITHM_VERSION)
        return {'scope': scope, 'enabled': enabled, 'version': row[0] if row else None, 'modelCompatible':compatible,
                'holdout': row[1] if row else None, 'evaluated': json.loads(row[2]) if row and row[2] else None,
                'weights': json.loads(model[0]) if compatible else dict(BASE_WEIGHTS),
                'validation': json.loads(model[1]) if model else None, 'parent': model[3] if model else None}

    def resolve(self, source, requested):
        state = self.state(source)
        # Explicit custom profiles retain their intended weights. Models fit the
        # default family; applying them to unrelated manual profiles is unsound.
        compatible = set(requested) == set(BASE_WEIGHTS) and all(abs(requested[n]-BASE_WEIGHTS[n]) < 1e-8 for n in BASE_WEIGHTS)
        applied = state['enabled'] and state['version'] is not None and state['modelCompatible'] and compatible
        return {'weights': state['weights'] if applied else requested, 'version': state['version'] if applied else None,
                'scope': state['scope'], 'applied': applied, 'enabled': state['enabled'], 'manualProfile': not compatible}

    def records(self, source):
        scope = scope_key(source)
        with self.store.connect() as db:
            rows = [json.loads(row[0]) for row in db.execute('SELECT payload FROM reviews ORDER BY updated DESC')]
        return sorted([r for r in rows if scope_key(r['source']) == scope and
                       (r['decision'] == 'approved' or r['decision'] == 'rejected' and r.get('category') == 'selection') and len(features(r)) >= 2],
                       key=lambda r: r['updatedAt'], reverse=True)[:200]

    def evaluate(self, source):
        state, records = self.state(source), self.records(source)
        progress = {'eligible': len(records), 'minimum': 30, 'approved': sum(r['decision'] == 'approved' for r in records),
                    'rejected': sum(r['decision'] == 'rejected' for r in records), 'videos': len({video_key(r) for r in records})}
        result = {**state, 'progress': progress, 'status': 'waiting_for_reviews'}
        if not state['enabled']:
            return {**result, 'status': 'disabled'}
        if len(records) < 30:
            return result
        groups = {video_key(r) for r in records}
        balanced = lambda rs, n, k: len(rs) >= n and all(sum(r['decision'] == d for r in rs) >= k for d in ('approved','rejected'))
        eligible = [g for g in sorted(groups) if balanced([r for r in records if video_key(r) == g], 8, 3) and
                    balanced([r for r in records if video_key(r) != g], 20, 5) and len(groups-{g}) >= 2]
        holdout = state['holdout'] or next(iter(eligible), None)
        if not holdout or holdout not in eligible:
            return {**result, 'status': 'waiting_for_balanced_videos'}
        # Reserve by identity/counts, before seeing model performance. Persist the
        # choice so validation cannot move to an easier video on a later attempt.
        with self.store.connect() as db:
            db.execute('INSERT OR IGNORE INTO calibration_scopes(scope,holdout) VALUES (?,?)', (state['scope'],holdout))
            db.execute('UPDATE calibration_scopes SET holdout=COALESCE(holdout,?) WHERE scope=?', (holdout,state['scope']))
        latest = self.state(source)
        if latest['version'] != state['version'] or latest['holdout'] != holdout:
            return {**result, 'status': 'retry_on_next_review'}
        signatures = {r['id']: r['updatedAt'] for r in records}
        previous = (state.get('evaluated') or {}).get('signatures',{}) if (state.get('evaluated') or {}).get('algorithmVersion') == ALGORITHM_VERSION else {}
        changes = sum(previous.get(k) != v for k,v in signatures.items()) + len(set(previous)-set(signatures))
        if previous and changes < 10:
            return {**result, 'status': 'waiting_for_new_reviews', 'newReviews': changes}
        training = [r for r in records if video_key(r) != holdout]
        validation = [r for r in records if video_key(r) == holdout]
        weights = fit(state['weights'],training)
        old = measure(state['weights'],pairs(validation))
        new = measure(weights,pairs(validation)) if weights else None
        accepted = bool(old and new and new['loss'] < old['loss']*.995 and new['accuracy'] >= old['accuracy'])
        evaluation = {'algorithmVersion': ALGORITHM_VERSION, 'signatures': signatures, 'holdoutVideo': holdout,
                      'trainingIds': [r['id'] for r in training], 'validationIds': [r['id'] for r in validation],
                      'before': old, 'after': new, 'accepted': accepted, 'candidateWeights': weights,
                      'detail': 'Held-out reviewed video; ranking preference estimate, not population approval or virality.'}
        now = datetime.now(timezone.utc).isoformat()
        with self.store.connect() as db:
            current = db.execute('SELECT active,evaluated FROM calibration_scopes WHERE scope=?',(state['scope'],)).fetchone()
            if current[0] != state['version'] or current[1] != (json.dumps(state['evaluated']) if state['evaluated'] else None):
                return {**result,'status':'retry_on_next_review'}
            if accepted:
                cursor = db.execute('INSERT INTO weight_models(scope,parent,weights,evaluation,created) VALUES (?,?,?,?,?)',
                                    (state['scope'],state['version'],json.dumps(weights),json.dumps(evaluation),now))
                db.execute('UPDATE calibration_scopes SET active=? WHERE scope=?',(cursor.lastrowid,state['scope']))
            db.execute('UPDATE calibration_scopes SET evaluated=? WHERE scope=?',(json.dumps(evaluation),state['scope']))
            db.execute('INSERT INTO calibration_events(scope,payload,created) VALUES (?,?,?)',(state['scope'],json.dumps({'operation':'evaluate',**evaluation}),now))
        return {**self.state(source), 'progress':progress, 'status':'activated' if accepted else 'validation_did_not_improve'}

    def configure(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('Opção de aprendizagem inválida.')
        with self.store.connect() as db:
            db.execute('UPDATE learning_settings SET enabled=? WHERE id=1',(int(enabled),))

    def rollback(self, source):
        state = self.state(source)
        with self.store.connect() as db:
            db.execute('UPDATE calibration_scopes SET active=? WHERE scope=? AND active IS ?', (state['parent'],state['scope'],state['version']))
            db.execute('INSERT INTO calibration_events(scope,payload,created) VALUES (?,?,?)',(state['scope'],json.dumps({'operation':'rollback','from':state['version'],'to':state['parent']}),datetime.now(timezone.utc).isoformat()))
        return self.state(source)


def safe_evaluate(store, source):
    # A fitting failure must never erase a successfully committed human label.
    try:
        return WeightCalibrator(store).evaluate(source)
    except Exception as error:
        return {'status': 'error', 'detail': str(error), 'reviewSaved': True}
