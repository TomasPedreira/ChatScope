"""Learn bounded preamble/reaction padding from explicit corrected source times.

Free-text complaints cannot establish the direction or size of a correction.
Validation measures padding error in seconds, not future approval probability.
"""
from datetime import datetime,timezone
import json
import math
import statistics

from .review_calibration import scope_key,WeightCalibrator

BASE_BOUNDARIES={'preRollSeconds':8.,'reactionSeconds':3.}


def boundary_target(record):
    candidate=record['candidate'];metadata=(candidate.get('scoring') or {}).get('boundaries') or {}
    onset,ending=metadata.get('momentStart'),metadata.get('momentEnd')
    if any(type(t) not in (int,float) or not math.isfinite(t) for t in (onset,ending)) or ending<=onset:
        return None
    correction=record.get('correctedRange')
    if record['decision']=='approved':target=candidate
    elif record['decision']=='rejected' and record.get('category') in ('context','duration') and correction:target=correction
    else:return None
    # Padding cannot fix a requested cut inside the core interaction. Keep that
    # label for resegmentation work rather than pretending a padding fit fixes it.
    if target['start']>onset+.1 or target['end']<ending-.1:return None
    return {'preRollSeconds':max(0.,min(30.,onset-target['start'])),
            'reactionSeconds':max(0.,min(15.,target['end']-ending))}


def padding_error(values,records):
    targets=[boundary_target(r) for r in records]
    return sum(abs(values[key]-target[key]) for target in targets for key in BASE_BOUNDARIES)/(2*len(targets))


class BoundaryCalibrator:
    def __init__(self,store):
        self.store=store
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS boundary_scopes (scope TEXT PRIMARY KEY,active INTEGER,holdout TEXT,evaluated TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS boundary_models (version INTEGER PRIMARY KEY AUTOINCREMENT,scope TEXT NOT NULL,parent INTEGER,parameters TEXT NOT NULL,evaluation TEXT NOT NULL,created TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS boundary_events (id INTEGER PRIMARY KEY,scope TEXT NOT NULL,payload TEXT NOT NULL,created TEXT NOT NULL)')

    def state(self,source):
        scope=scope_key(source)
        with self.store.connect() as db:
            row=db.execute('SELECT active,holdout,evaluated FROM boundary_scopes WHERE scope=?',(scope,)).fetchone()
            model=db.execute('SELECT parameters,evaluation,parent FROM boundary_models WHERE version=?',(row[0],)).fetchone() if row and row[0] else None
        return {'scope':scope,'version':row[0] if row else None,'holdout':row[1] if row else None,
                'evaluated':json.loads(row[2]) if row and row[2] else None,'parameters':json.loads(model[0]) if model else dict(BASE_BOUNDARIES),
                'validation':json.loads(model[1]) if model else None,'parent':model[2] if model else None}

    def records(self,source):
        with self.store.connect() as db:records=[json.loads(r[0]) for r in db.execute('SELECT payload FROM reviews ORDER BY updated DESC')]
        return [r for r in records if scope_key(r['source'])==scope_key(source) and boundary_target(r) is not None][:200]

    def resolve(self,source,requested):
        state=self.state(source)
        compatible=all(abs(requested.get(k,v)-v)<1e-8 for k,v in BASE_BOUNDARIES.items())
        enabled=WeightCalibrator(self.store).state(source)['enabled']
        fits=state['parameters']['preRollSeconds']+state['parameters']['reactionSeconds']+requested.get('minimumSeconds',5)<=requested.get('maximumSeconds',90)
        applied=enabled and compatible and fits and state['version'] is not None
        return {'applied':applied,'version':state['version'] if applied else None,'scope':state['scope'],
                'overrides':state['parameters'] if applied else {},'manualProfile':not compatible,'fitsProfileBudget':fits}

    def evaluate(self,source):
        state=self.state(source);records=self.records(source)
        corrected=lambda rs:sum(r['decision']=='rejected' for r in rs)
        approved=lambda rs:sum(r['decision']=='approved' for r in rs)
        progress={'eligible':len(records),'corrected':corrected(records),'minimum':18}
        result={**state,'progress':progress,'status':'waiting_for_corrected_boundaries'}
        if not WeightCalibrator(self.store).state(source)['enabled']:return {**result,'status':'disabled'}
        groups={str(r['source']['id']) for r in records}
        if len(records)<18 or len(groups)<3:return result
        eligible=[]
        for group in sorted(groups):
            train=[r for r in records if str(r['source']['id'])!=group];validation=[r for r in records if str(r['source']['id'])==group]
            if len(train)>=12 and corrected(train)>=6 and approved(train)>=4 and len(validation)>=6 and corrected(validation)>=3 and approved(validation)>=2:
                eligible.append(group)
        holdout=state['holdout'] or next(iter(eligible),None)
        if not holdout or holdout not in eligible:return result
        signatures={r['id']:r['updatedAt'] for r in records};previous=(state['evaluated'] or {}).get('signatures',{})
        if previous and sum(previous.get(k)!=v for k,v in signatures.items())+len(set(previous)-set(signatures))<6:
            return {**result,'status':'waiting_for_new_corrections'}
        training=[r for r in records if str(r['source']['id'])!=holdout];validation=[r for r in records if str(r['source']['id'])==holdout]
        # Reserve a video's identity before fitting; selection uses counts only.
        with self.store.connect() as db:
            db.execute('INSERT OR IGNORE INTO boundary_scopes(scope,holdout) VALUES (?,?)',(state['scope'],holdout))
            db.execute('UPDATE boundary_scopes SET holdout=COALESCE(holdout,?) WHERE scope=?',(holdout,state['scope']))
        if self.state(source)['holdout']!=holdout:return {**result,'status':'retry_on_next_review'}
        targets=[boundary_target(r) for r in training]
        limits={'preRollSeconds':2.,'reactionSeconds':1.}
        candidate={key:max(state['parameters'][key]-limits[key],min(state['parameters'][key]+limits[key],statistics.median(t[key] for t in targets))) for key in BASE_BOUNDARIES}
        before=padding_error(state['parameters'],validation);after=padding_error(candidate,validation)
        positives=[r for r in validation if r['decision']=='approved']
        accepted=after<before*.95 and padding_error(candidate,positives)<=padding_error(state['parameters'],positives)+.25
        evaluation={'version':1,'signatures':signatures,'holdoutVideo':holdout,'trainingIds':[r['id'] for r in training],
            'validationIds':[r['id'] for r in validation],'beforePaddingMAESeconds':before,'afterPaddingMAESeconds':after,
            'accepted':accepted,'candidate':candidate,'detail':'Held-out padding target error; not measured approval improvement.'}
        now=datetime.now(timezone.utc).isoformat()
        with self.store.connect() as db:
            current=db.execute('SELECT active,evaluated FROM boundary_scopes WHERE scope=?',(state['scope'],)).fetchone()
            if current[0]!=state['version'] or current[1]!=(json.dumps(state['evaluated']) if state['evaluated'] else None):return {**result,'status':'retry_on_next_review'}
            if accepted:
                version=db.execute('INSERT INTO boundary_models(scope,parent,parameters,evaluation,created) VALUES (?,?,?,?,?)',
                    (state['scope'],state['version'],json.dumps(candidate),json.dumps(evaluation),now)).lastrowid
                db.execute('UPDATE boundary_scopes SET active=? WHERE scope=?',(version,state['scope']))
            db.execute('UPDATE boundary_scopes SET evaluated=? WHERE scope=?',(json.dumps(evaluation),state['scope']))
            db.execute('INSERT INTO boundary_events(scope,payload,created) VALUES (?,?,?)',(state['scope'],json.dumps(evaluation),now))
        return {**self.state(source),'progress':progress,'status':'activated' if accepted else 'validation_did_not_improve'}

    def rollback(self,source):
        state=self.state(source)
        with self.store.connect() as db:
            db.execute('UPDATE boundary_scopes SET active=? WHERE scope=? AND active IS ?',(state['parent'],state['scope'],state['version']))
            db.execute('INSERT INTO boundary_events(scope,payload,created) VALUES (?,?,?)',(state['scope'],json.dumps({'operation':'rollback','from':state['version'],'to':state['parent']}),datetime.now(timezone.utc).isoformat()))
        return self.state(source)


def safe_boundary_evaluate(store,source):
    try:return BoundaryCalibrator(store).evaluate(source)
    except Exception as error:return {'status':'error','detail':str(error),'reviewSaved':True}
