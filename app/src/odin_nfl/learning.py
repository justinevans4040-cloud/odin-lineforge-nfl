from __future__ import annotations

import json
import math
import statistics
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from .db import Database
from .temporal import is_pregame_forecast, as_utc
from .sim_probability import from_margin_total, variance_multiplier
from .domain import canonical_json, sha256_json
from .models import (
    AdaptiveFootballModel,
    BaselineFootballModel,
    LearnedFootballModel,
    LearnedStructuralModel,
    margin_factor_signals,
    total_factor_signals,
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')


@dataclass(frozen=True)
class CandidateTrainingResult:
    model_id: str
    version: str
    training_rows: int
    validation_rows: int
    candidate_mae: float
    baseline_mae: float
    promotion_eligible: bool


@dataclass(frozen=True)
class StructuralCandidateTrainingResult:
    model_id: str
    version: str
    training_rows: int
    validation_rows: int
    candidate_margin_mae: float
    baseline_margin_mae: float
    candidate_total_mae: float
    baseline_total_mae: float
    candidate_brier: float
    baseline_brier: float
    promotion_eligible: bool


@dataclass(frozen=True)
class AdaptiveFactorTrainingResult:
    model_id: str
    version: str
    training_rows: int
    validation_rows: int
    adaptive_margin_mae: float
    baseline_margin_mae: float
    adaptive_total_mae: float
    baseline_total_mae: float
    adaptive_brier: float
    baseline_brier: float
    margin_alpha: float
    total_alpha: float
    activated: bool
    reused: bool = False


class CandidateTrainer:
    def __init__(self, database: Database, *, min_samples: int = 200, min_mae_improvement: float = 0.10):
        self.database=database
        self.min_samples=min_samples
        self.min_mae_improvement=min_mae_improvement

    def _training_season_filter(self) -> str:
        return "AND COALESCE(gm.season_type, 'REG') != 'PRE'"

    @staticmethod
    def _pregame_rows(rows):
        # One forecast per game; never train live 2026 predictions made after kickoff.
        # Historical replay seasons remain available as separately classified backtests.
        found = set()
        for row in rows:
            game_id = str(row["game_id"])
            if game_id in found:
                continue
            if not is_pregame_forecast(
                str(row["commence_time"]), str(row["forecast_created_at"]),
                int(row["game_season"]), str(row["feature_observed_at"])
            ):
                continue
            found.add(game_id)
            yield row

    def _samples(self):
        season_filter = self._training_season_filter()
        rows=self.database.all(f'''
            SELECT g.commence_time,g.game_id,fs.values_json,cf.expected_margin,
                   (s.actual_home-s.actual_away) AS actual_margin,
                   g.season AS game_season,cf.created_at AS forecast_created_at,fs.observed_at AS feature_observed_at
            FROM core_forecasts cf
            JOIN games g ON g.game_id=cf.game_id
            LEFT JOIN game_metadata gm ON gm.game_id=g.game_id
            JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id
            JOIN evaluations e ON e.forecast_id=cf.forecast_id
            JOIN settlements s ON s.settlement_id=e.settlement_id
            WHERE s.revision=(SELECT MAX(s2.revision) FROM settlements s2 WHERE s2.game_id=s.game_id)
            {season_filter}
            ORDER BY g.commence_time,g.game_id,cf.created_at DESC
        ''')
        return [
            (str(r['commence_time']),str(r['game_id']),{str(k):float(v) for k,v in json.loads(r['values_json']).items()},float(r['expected_margin']),float(r['actual_margin']))
            for r in self._pregame_rows(rows)
        ]

    def train_margin_candidate(self, *, iterations: int=2000, learning_rate: float=.03, l2: float=.02) -> CandidateTrainingResult:
        rows=self._samples()
        if len(rows) < self.min_samples:
            raise RuntimeError(f'need at least {self.min_samples} settled forecasts; found {len(rows)}')
        split=max(1,min(len(rows)-1,int(len(rows)*.8)))
        train=rows[:split]; val=rows[split:]
        feature_names=sorted({name for _,_,f,_,_ in train for name,val0 in f.items() if math.isfinite(float(val0))})
        if not feature_names:
            raise RuntimeError('no numeric features available for challenger training')
        means={name:statistics.fmean([f.get(name,0.0) for _,_,f,_,_ in train]) for name in feature_names}
        scales={}
        for name in feature_names:
            vals=[f.get(name,means[name]) for _,_,f,_,_ in train]
            scales[name]=max(statistics.pstdev(vals),1e-9)

        def vector(f):
            return [(f.get(name,means[name])-means[name])/scales[name] for name in feature_names]
        x=[vector(f) for _,_,f,_,_ in train]
        y=[target for *_,target in train]
        intercept,weights=self._fit_linear(x,y,iterations=iterations,learning_rate=learning_rate,l2=l2)
        coeff=dict(zip(feature_names,weights))
        def candidate_pred(f):
            return intercept+sum(coeff[name]*((f.get(name,means[name])-means[name])/scales[name]) for name in feature_names)
        candidate_errors=[abs(candidate_pred(f)-target) for _,_,f,_,target in val]
        baseline_errors=[abs(base-target) for _,_,_,base,target in val]
        candidate_mae=statistics.fmean(candidate_errors)
        baseline_mae=statistics.fmean(baseline_errors)
        eligible=(len(rows)>=self.min_samples and len(val)>=1 and candidate_mae <= baseline_mae-self.min_mae_improvement)
        model_id=str(uuid.uuid4())
        version=f'nfl-margin-candidate-{utc_now().replace(":","").replace("-","").replace(".","")}'
        artifact={'intercept':intercept,'coefficients':coeff,'means':means,'scales':scales}
        metrics={'candidate_mae':candidate_mae,'baseline_mae':baseline_mae,'mae_improvement':baseline_mae-candidate_mae,'chronological_split':.8}
        with self.database.transaction() as con:
            con.execute('''INSERT INTO model_versions(model_id,version,model_type,status,created_at,artifact_json,metrics_json,training_rows,validation_rows,promotion_eligible)
                           VALUES(?,?,?,?,?,?,?,?,?,?)''',(
                model_id,version,'learned_margin','candidate',utc_now(),canonical_json(artifact),canonical_json(metrics),len(train),len(val),int(eligible)
            ))
        return CandidateTrainingResult(model_id,version,len(train),len(val),candidate_mae,baseline_mae,eligible)

    def _structural_samples(self):
        season_filter = self._training_season_filter()
        rows=self.database.all(f'''
            SELECT DISTINCT g.commence_time,g.game_id,fs.values_json,
                   cf.expected_margin,cf.expected_total,cf.home_win_probability,
                   s.actual_home,s.actual_away,
                   g.season AS game_season,g.week AS game_week,cf.created_at AS forecast_created_at,fs.observed_at AS feature_observed_at
            FROM core_forecasts cf
            JOIN games g ON g.game_id=cf.game_id
            LEFT JOIN game_metadata gm ON gm.game_id=g.game_id
            JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id
            JOIN evaluations e ON e.forecast_id=cf.forecast_id
            JOIN settlements s ON s.settlement_id=e.settlement_id
            WHERE s.revision=(SELECT MAX(s2.revision) FROM settlements s2 WHERE s2.game_id=s.game_id)
            {season_filter}
            ORDER BY g.commence_time,g.game_id,cf.created_at DESC
        ''')
        out=[]
        for r in self._pregame_rows(rows):
            actual_home=float(r['actual_home']); actual_away=float(r['actual_away'])
            target_win=1.0 if actual_home>actual_away else 0.0 if actual_home<actual_away else 0.5
            out.append((
                str(r['commence_time']),str(r['game_id']),{str(k):float(v) for k,v in json.loads(r['values_json']).items()},
                float(r['expected_margin']),float(r['expected_total']),float(r['home_win_probability']),
                actual_home-actual_away,actual_home+actual_away,target_win,
                int(r['game_season']),int(r['game_week'] or 0),
            ))
        return out

    @staticmethod
    def _fit_linear(x, y, *, iterations: int, learning_rate: float, l2: float):
        intercept=statistics.fmean(y); weights=[0.0]*(len(x[0]) if x else 0)
        for _ in range(iterations):
            gi=0.0; gw=[0.0]*len(weights)
            for vec,target in zip(x,y):
                pred=intercept+sum(w*v for w,v in zip(weights,vec))
                err=pred-target; gi+=err
                for j,v in enumerate(vec): gw[j]+=err*v
            n=float(len(x)); intercept-=learning_rate*gi/n
            for j in range(len(weights)):
                weights[j]-=learning_rate*((gw[j]/n)+l2*weights[j])
        return intercept,weights

    @staticmethod
    def _fit_logistic(x, y, *, iterations: int, learning_rate: float, l2: float):
        mean_y=min(.999,max(.001,statistics.fmean(y)))
        intercept=math.log(mean_y/(1-mean_y)); weights=[0.0]*(len(x[0]) if x else 0)
        for _ in range(iterations):
            gi=0.0; gw=[0.0]*len(weights)
            for vec,target in zip(x,y):
                z=max(-30.0,min(30.0,intercept+sum(w*v for w,v in zip(weights,vec))))
                pred=1.0/(1.0+math.exp(-z))
                err=pred-target; gi+=err
                for j,v in enumerate(vec): gw[j]+=err*v
            n=float(len(x)); intercept-=learning_rate*gi/n
            for j in range(len(weights)):
                weights[j]-=learning_rate*((gw[j]/n)+l2*weights[j])
        return intercept,weights

    @staticmethod
    def _fit_logistic_offset(x, y, offsets, *, iterations: int, learning_rate: float, l2: float):
        intercept=0.0; weights=[0.0]*(len(x[0]) if x else 0)
        for _ in range(iterations):
            gi=0.0; gw=[0.0]*len(weights)
            for vec,target,offset in zip(x,y,offsets):
                z=max(-30.0,min(30.0,offset+intercept+sum(w*v for w,v in zip(weights,vec))))
                pred=1.0/(1.0+math.exp(-z))
                err=pred-target; gi+=err
                for j,v in enumerate(vec): gw[j]+=err*v
            n=float(len(x)); intercept-=learning_rate*gi/n
            for j in range(len(weights)):
                weights[j]-=learning_rate*((gw[j]/n)+l2*weights[j])
        return intercept,weights

    @staticmethod
    def _baseline_logit(probability: float) -> float:
        p=min(1.0-1e-9,max(1e-9,float(probability)))
        return math.log(p/(1.0-p))

    def train_structural_candidate(self, *, iterations: int=4000, learning_rate: float=.03, l2: float=.015,
                                   min_total_mae_improvement: float=.10, max_brier_degradation: float=.02) -> StructuralCandidateTrainingResult:
        rows=self._structural_samples()
        if len(rows)<self.min_samples:
            raise RuntimeError(f'need at least {self.min_samples} settled forecasts; found {len(rows)}')

        baseline_model=BaselineFootballModel()

        def fit_bundle(train_rows, fit_iterations):
            feature_names=sorted({name for _,_,f,*_ in train_rows for name,value in f.items() if math.isfinite(float(value))})
            if not feature_names:
                raise RuntimeError('no numeric features available for challenger training')
            means={name:statistics.fmean([f.get(name,0.0) for _,_,f,*_ in train_rows]) for name in feature_names}
            scales={}
            for name in feature_names:
                vals=[f.get(name,means[name]) for _,_,f,*_ in train_rows]
                scales[name]=max(statistics.pstdev(vals),1e-9)
            def vector(f):
                return [(f.get(name,means[name])-means[name])/scales[name] for name in feature_names]
            x=[vector(r[2]) for r in train_rows]
            margin_targets=[]; total_targets=[]; win_targets=[]; win_offsets=[]
            for r in train_rows:
                base=baseline_model.predict(r[2])
                margin_targets.append(r[6]-base.expected_margin)
                total_targets.append(r[7]-base.expected_total)
                win_targets.append(r[8])
                win_offsets.append(CandidateTrainer._baseline_logit(base.home_win_probability))
            mi,mw=self._fit_linear(x,margin_targets,iterations=fit_iterations,learning_rate=learning_rate,l2=l2)
            ti,tw=self._fit_linear(x,total_targets,iterations=fit_iterations,learning_rate=learning_rate,l2=l2)
            wi,ww=self._fit_logistic_offset(x,win_targets,win_offsets,iterations=fit_iterations,learning_rate=learning_rate,l2=l2)
            return feature_names,means,scales,mi,mw,ti,tw,wi,ww,vector,baseline_model

        # Expanding-window walk-forward validation. Each validation observation is
        # chronologically later than every row used to fit its fold model.
        n=len(rows)
        initial=max(20,int(n*.50))
        initial=min(initial,n-3)
        remaining=n-initial
        fold_size=max(1,remaining//3)
        folds=[]
        candidate_margin_errors=[]; baseline_margin_errors=[]
        candidate_total_errors=[]; baseline_total_errors=[]
        candidate_brier_errors=[]; baseline_brier_errors=[]
        fold_iterations=max(200,min(iterations,iterations//3 if iterations>=600 else iterations))
        for fold_index in range(3):
            train_end=initial+fold_index*fold_size
            if train_end>=n: break
            val_end=n if fold_index==2 else min(n,train_end+fold_size)
            validation=rows[train_end:val_end]
            if not validation: continue
            train_rows=rows[:train_end]
            _fn,_means,_scales,mi,mw,ti,tw,wi,ww,vector,baseline_model=fit_bundle(train_rows,fold_iterations)
            cm=[]; bm=[]; ct=[]; bt=[]; cb=[]; bb=[]
            for r in validation:
                z=vector(r[2])
                base=baseline_model.predict(r[2])
                pm=base.expected_margin+mi+sum(w*v for w,v in zip(mw,z))
                pt=min(80.0,max(20.0,base.expected_total+ti+sum(w*v for w,v in zip(tw,z))))
                logit=max(-30.0,min(30.0,CandidateTrainer._baseline_logit(base.home_win_probability)+wi+sum(w*v for w,v in zip(ww,z))))
                pw=1.0/(1.0+math.exp(-logit))
                cm.append(abs(pm-r[6])); bm.append(abs(base.expected_margin-r[6]))
                ct.append(abs(pt-r[7])); bt.append(abs(base.expected_total-r[7]))
                cb.append((pw-r[8])**2); bb.append((base.home_win_probability-r[8])**2)
            candidate_margin_errors.extend(cm); baseline_margin_errors.extend(bm)
            candidate_total_errors.extend(ct); baseline_total_errors.extend(bt)
            candidate_brier_errors.extend(cb); baseline_brier_errors.extend(bb)
            fold_metrics={
                'fold':fold_index+1,'train_rows':len(train_rows),'validation_rows':len(validation),
                'candidate_margin_mae':statistics.fmean(cm),'baseline_margin_mae':statistics.fmean(bm),
                'candidate_total_mae':statistics.fmean(ct),'baseline_total_mae':statistics.fmean(bt),
                'candidate_brier':statistics.fmean(cb),'baseline_brier':statistics.fmean(bb),
            }
            fold_metrics['passed']=(
                fold_metrics['candidate_margin_mae'] < fold_metrics['baseline_margin_mae'] and
                fold_metrics['candidate_total_mae'] < fold_metrics['baseline_total_mae'] and
                fold_metrics['candidate_brier'] <= fold_metrics['baseline_brier']+float(max_brier_degradation)
            )
            folds.append(fold_metrics)
        if not folds:
            raise RuntimeError('not enough chronological rows for walk-forward validation')

        candidate_margin_mae=statistics.fmean(candidate_margin_errors)
        baseline_margin_mae=statistics.fmean(baseline_margin_errors)
        candidate_total_mae=statistics.fmean(candidate_total_errors)
        baseline_total_mae=statistics.fmean(baseline_total_errors)
        candidate_brier=statistics.fmean(candidate_brier_errors)
        baseline_brier=statistics.fmean(baseline_brier_errors)
        majority_pass=sum(1 for f in folds if f['passed']) >= (len(folds)//2+1)
        eligible=(
            candidate_margin_mae <= baseline_margin_mae-self.min_mae_improvement and
            candidate_total_mae <= baseline_total_mae-float(min_total_mae_improvement) and
            candidate_brier <= baseline_brier+float(max_brier_degradation) and
            majority_pass
        )

        # Once the forward tests are frozen, fit the deployable challenger on all
        # available settled history. It will only be used on future games after promotion.
        feature_names,means,scales,mi,mw,ti,tw,wi,ww,_,_=fit_bundle(rows,iterations)
        mcoef=dict(zip(feature_names,mw)); tcoef=dict(zip(feature_names,tw)); wcoef=dict(zip(feature_names,ww))
        model_id=str(uuid.uuid4()); version=f'nfl-structural-candidate-{utc_now().replace(":","").replace("-","").replace(".","")}'
        artifact={
            'feature_names':feature_names,'means':means,'scales':scales,
            'margin_intercept':mi,'margin_coefficients':mcoef,
            'total_intercept':ti,'total_coefficients':tcoef,
            'win_intercept':wi,'win_coefficients':wcoef,
            'residual_on_baseline':True,
        }
        metrics={
            'candidate_margin_mae':candidate_margin_mae,'baseline_margin_mae':baseline_margin_mae,
            'candidate_total_mae':candidate_total_mae,'baseline_total_mae':baseline_total_mae,
            'candidate_brier':candidate_brier,'baseline_brier':baseline_brier,
            'validation_method':'expanding_walkforward_residual_v03','walkforward_folds':folds,
            'walkforward_majority_pass':majority_pass,
            'baseline_anchor':BaselineFootballModel.version,
        }
        validation_rows=sum(f['validation_rows'] for f in folds)
        with self.database.transaction() as con:
            con.execute('''INSERT INTO model_versions(model_id,version,model_type,status,created_at,artifact_json,metrics_json,training_rows,validation_rows,promotion_eligible)
                           VALUES(?,?,?,?,?,?,?,?,?,?)''',(
                model_id,version,'learned_structural','candidate',utc_now(),canonical_json(artifact),canonical_json(metrics),len(rows),validation_rows,int(eligible)
            ))
        return StructuralCandidateTrainingResult(
            model_id,version,len(rows),validation_rows,candidate_margin_mae,baseline_margin_mae,
            candidate_total_mae,baseline_total_mae,candidate_brier,baseline_brier,eligible
        )


class AdaptiveFactorTrainer(CandidateTrainer):
    """Learns interpretable, bounded corrections while keeping CORE .3 intact."""

    _alphas=(0.0,.05,.10,.20,.35,.50,.75,1.0)
    # Optional clamp on standardized signals (training and serving). Disabled:
    # the 2026 weeks 1-10 out-of-sample replay showed clipping at 3/4/5 sigma
    # raised Brier (0.21910 unclipped vs 0.21996/0.21936/0.21928), so the
    # clamp stays available in the model but is not applied by the trainer.
    SIGNAL_CLIP=None
    # A factor needs this many non-zero, provably-pregame samples before a
    # correction may be learned for it.
    MIN_FACTOR_SUPPORT=200
    # Lookahead audit: historical-replay weather comes from the nflverse
    # schedule's game-day temp/wind (observed conditions, not a pregame
    # forecast), so it is not provably pregame. These signals are neutralized
    # for replay seasons and learned only from live 2026+ pregame snapshots.
    NOT_PROVABLY_PREGAME_HISTORICAL={
        'margin':('weather_interaction',),
        'total':('weather_scoring',),
    }
    LIVE_SEASON=2026
    _last_excluded={}

    @staticmethod
    def _fit_linear_weighted(x,y,sample_weights,*,iterations,learning_rate,l2):
        intercept=statistics.fmean(y)
        weights=[0.0]*(len(x[0]) if x else 0)
        weight_sum=max(1e-9,sum(sample_weights))
        for _ in range(iterations):
            gi=0.0
            gw=[0.0]*len(weights)
            for vec,target,sample_weight in zip(x,y,sample_weights):
                pred=intercept+sum(weight*value for weight,value in zip(weights,vec))
                err=pred-target
                gi+=sample_weight*err
                for index,value in enumerate(vec):
                    gw[index]+=sample_weight*err*value
            intercept-=learning_rate*gi/weight_sum
            for index in range(len(weights)):
                weights[index]-=learning_rate*((gw[index]/weight_sum)+l2*weights[index])
        return intercept,weights

    @classmethod
    def _row_signals(cls, row, signal_fn, dimension):
        signals=dict(signal_fn(row[2]))
        season=int(row[9]) if len(row)>9 else int(str(row[0])[:4])
        if dimension and season<cls.LIVE_SEASON:
            for name in cls.NOT_PROVABLY_PREGAME_HISTORICAL.get(dimension,()):
                signals.pop(name,None)
        return signals

    @staticmethod
    def _factor_bundle(rows, signal_fn, target_index, prediction_name, *, iterations, learning_rate, l2,
                       dimension=None, robust=False):
        model=BaselineFootballModel()
        cls=AdaptiveFactorTrainer
        all_names=sorted(signal_fn(rows[0][2]))
        if robust:
            row_signals=[cls._row_signals(row,signal_fn,dimension) for row in rows]
            names=[]
            excluded={}
            # Support floor scales down only for tiny (test/bootstrap) datasets.
            min_support=min(cls.MIN_FACTOR_SUPPORT,max(10,math.ceil(.25*len(rows))))
            for name in all_names:
                values=[sig[name] for sig in row_signals if name in sig]
                support=sum(abs(v)>1e-9 for v in values)
                if support<min_support or len(values)<2:
                    excluded[name]=support
                    continue
                names.append(name)
            means={name:statistics.fmean(sig[name] for sig in row_signals if name in sig) for name in names}
            scales={
                name:max(statistics.pstdev([sig[name] for sig in row_signals if name in sig]),1e-9)
                for name in names
            }
            clip=cls.SIGNAL_CLIP if cls.SIGNAL_CLIP is not None else float('inf')
            def zvec(signals):
                return [max(-clip,min(clip,(signals.get(name,means[name])-means[name])/scales[name])) for name in names]
            def vector(features):
                return zvec(signal_fn(features))
            x=[zvec(sig) for sig in row_signals]
            cls._last_excluded={**cls._last_excluded,str(dimension):excluded}
        else:
            names=all_names
            means={name:statistics.fmean(signal_fn(row[2])[name] for row in rows) for name in names}
            scales={
                name:max(statistics.pstdev(signal_fn(row[2])[name] for row in rows),1e-9)
                for name in names
            }
            def vector(features):
                signals=signal_fn(features)
                return [(signals[name]-means[name])/scales[name] for name in names]
            x=[vector(row[2]) for row in rows]
        targets=[
            row[target_index]-float(getattr(model.predict(row[2]),prediction_name))
            for row in rows
        ]
        newest=max(int(str(row[0])[:4]) for row in rows)
        recency_weights=[0.5**(max(0,newest-int(str(row[0])[:4]))/6.0) for row in rows]
        intercept,weights=AdaptiveFactorTrainer._fit_linear_weighted(
            x,targets,recency_weights,iterations=iterations,learning_rate=learning_rate,l2=l2,
        )
        return names,means,scales,intercept,dict(zip(names,weights)),vector

    @staticmethod
    def _memory(coefficients, rows, signal_fn):
        memory={}
        for name,coefficient in coefficients.items():
            values=[float(signal_fn(row[2]).get(name,0.0)) for row in rows]
            support=sum(abs(value)>1e-9 for value in values)
            memory[name]={
                'correction_points_per_std':float(coefficient),
                'direction':'increase' if coefficient>0 else 'decrease' if coefficient<0 else 'hold',
                'nonzero_samples':support,
                'mean_abs_signal':statistics.fmean(abs(value) for value in values) if values else 0.0,
            }
        return memory

    def _prospective_games_since_incumbent(self, incumbent) -> int:
        # A challenger cannot displace an incumbent on recycled historical
        # backtests alone. Require real, after-incumbent live outcomes generated
        # by the incumbent itself, using actual pregame features.
        version = f"{BaselineFootballModel.version}+{incumbent['version']}"
        rows = self.database.all(
            "SELECT DISTINCT g.game_id,g.season,g.commence_time,cf.created_at,"
            "fs.observed_at AS feature_observed_at,s.settled_at "
            "FROM core_forecasts cf JOIN games g ON g.game_id=cf.game_id "
            "JOIN feature_snapshots fs ON fs.feature_snapshot_id=cf.feature_snapshot_id "
            "JOIN settlements s ON s.game_id=g.game_id "
            "WHERE g.season>=2026 AND cf.model_version=? AND s.settled_at>?",
            (version, str(incumbent["created_at"])),
        )
        return len({
            str(row["game_id"]) for row in rows
            if is_pregame_forecast(
                str(row["commence_time"]),str(row["created_at"]),
                int(row["season"]),str(row["feature_observed_at"])
            )
        })

    def _prospective_head_to_head(self, rows, incumbent, margin_alpha, total_alpha, *, iterations, learning_rate, l2):
        created=as_utc(str(incumbent['created_at']))
        window=[
            row for row in rows
            if len(row)>10 and int(row[9])>=self.LIVE_SEASON and as_utc(str(row[0]),kickoff=True)>created
        ]
        weeks={(int(row[9]),int(row[10])) for row in window}
        if len(window)<24 or len(weeks)<2:
            return {'passed':False,'reason':'insufficient_settled_post_incumbent_games','games':len(window),'weeks':len(weeks)}
        start=min(as_utc(str(row[0]),kickoff=True) for row in window)
        train=[row for row in rows if as_utc(str(row[0]),kickoff=True)<start]
        if len(train)<self.min_samples:
            return {'passed':False,'reason':'insufficient_pre_window_training_rows','train_rows':len(train)}
        mn,_,_,mi,mc,mvec=self._factor_bundle(
            train,margin_factor_signals,6,'expected_margin',iterations=iterations,learning_rate=learning_rate,l2=l2,
            dimension='margin',robust=True,
        )
        tn,_,_,ti,tc,tvec=self._factor_bundle(
            train,total_factor_signals,7,'expected_total',iterations=iterations,learning_rate=learning_rate,l2=l2,
            dimension='total',robust=True,
        )
        champion=AdaptiveFootballModel(learning_version=str(incumbent['version']),**json.loads(incumbent['artifact_json']))
        base_model=BaselineFootballModel()
        briers=[];margins=[];totals=[];by_week={}
        champion_wins=challenger_wins=graded=0
        for row in window:
            base=base_model.predict(row[2])
            c_margin=base.expected_margin+margin_alpha*(mi+sum(mc[n]*v for n,v in zip(mn,mvec(row[2]))))
            c_total=min(80.0,max(20.0,base.expected_total+total_alpha*(ti+sum(tc[n]*v for n,v in zip(tn,tvec(row[2]))))))
            champ=champion.predict(row[2])
            vm=variance_multiplier(row[2])
            a=from_margin_total(champ.expected_margin,champ.expected_total,vm)
            b=from_margin_total(c_margin,c_total,vm)
            win=row[8]
            bg=(a-win)**2-(b-win)**2
            briers.append(bg)
            margins.append(abs(champ.expected_margin-row[6])-abs(c_margin-row[6]))
            totals.append(abs(champ.expected_total-row[7])-abs(c_total-row[7]))
            if win!=0.5:
                graded+=1
                champion_wins+=int((a>=0.5)==(win==1.0))
                challenger_wins+=int((b>=0.5)==(win==1.0))
            by_week.setdefault(f'{int(row[9])}-{int(row[10]):02d}',[]).append(bg)
        positive=sum(statistics.fmean(v)>0 for v in by_week.values())
        out={
            'protocol':'odin-adaptive-prospective-h2h-v1',
            'games':len(window),'weeks':sorted(by_week),'train_rows':len(train),
            'window_start':start.isoformat(),
            'incumbent_version':str(incumbent['version']),
            'brier_gain':statistics.fmean(briers),
            'margin_mae_gain':statistics.fmean(margins),
            'total_mae_gain':statistics.fmean(totals),
            'positive_weeks':positive,
            'winner_games':graded,'champion_wins':champion_wins,'challenger_wins':challenger_wins,
        }
        out['passed']=bool(
            positive>=math.ceil(0.6*len(by_week)) and graded>=24 and challenger_wins>=champion_wins
            and out['brier_gain']>=0.0015
            and out['margin_mae_gain']>=-0.10 and out['total_mae_gain']>=-0.10
        )
        return out

    def train_and_activate(
        self,
        *,
        iterations:int=6000,
        learning_rate:float=.015,
        l2:float=.10,
        max_brier_degradation:float=.005,
    ) -> AdaptiveFactorTrainingResult:
        rows=self._structural_samples()
        if len(rows)<self.min_samples:
            raise RuntimeError(f'need at least {self.min_samples} settled forecasts; found {len(rows)}')
        fingerprint=sha256_json({
            'learner':'adaptive-factor-v4-simprob-support200-pregame-weather-mask-h2h',
            'rows':[[row[0],row[1],row[6],row[7],row[8]] for row in rows],
        })
        for existing in self.database.all(
            "SELECT * FROM model_versions WHERE model_type='adaptive_factor' ORDER BY created_at DESC LIMIT 20"
        ):
            try: metrics=json.loads(existing['metrics_json'] or '{}')
            except Exception: continue
            if metrics.get('training_fingerprint')==fingerprint:
                return AdaptiveFactorTrainingResult(
                    str(existing['model_id']),str(existing['version']),int(existing['training_rows']),int(existing['validation_rows']),
                    float(metrics['adaptive_margin_mae']),float(metrics['baseline_margin_mae']),
                    float(metrics['adaptive_total_mae']),float(metrics['baseline_total_mae']),
                    float(metrics['adaptive_brier']),float(metrics['baseline_brier']),
                    float(metrics['margin_alpha']),float(metrics['total_alpha']),
                    str(existing['status'])=='active',True,
                )

        n=len(rows)
        initial=max(40,int(n*.50))
        initial=min(initial,n-3)
        remaining=n-initial
        fold_size=max(1,remaining//3)
        margin_errors={alpha:[] for alpha in self._alphas}
        total_errors={alpha:[] for alpha in self._alphas}
        brier_errors={alpha:[] for alpha in self._alphas}
        folds=[]
        model=BaselineFootballModel()
        fold_iterations=max(600,min(iterations,iterations//3))
        for fold_index in range(3):
            train_end=initial+fold_index*fold_size
            if train_end>=n: break
            val_end=n if fold_index==2 else min(n,train_end+fold_size)
            train_rows=rows[:train_end]
            validation=rows[train_end:val_end]
            if not validation: continue
            mn,mm,ms,mi,mc,mvec=self._factor_bundle(
                train_rows,margin_factor_signals,6,'expected_margin',
                iterations=fold_iterations,learning_rate=learning_rate,l2=l2,
                dimension='margin',robust=True,
            )
            tn,tm,ts,ti,tc,tvec=self._factor_bundle(
                train_rows,total_factor_signals,7,'expected_total',
                iterations=fold_iterations,learning_rate=learning_rate,l2=l2,
                dimension='total',robust=True,
            )
            for row in validation:
                base=model.predict(row[2])
                margin_correction=mi+sum(mc[name]*value for name,value in zip(mn,mvec(row[2])))
                total_correction=ti+sum(tc[name]*value for name,value in zip(tn,tvec(row[2])))
                for alpha in self._alphas:
                    predicted_margin=base.expected_margin+alpha*margin_correction
                    predicted_total=min(80.0,max(20.0,base.expected_total+alpha*total_correction))
                    # Score the same probability path the live engine publishes:
                    # P(win)+0.5*P(tie) under the calibrated Poisson-Gamma v2 simulator.
                    predicted_win=from_margin_total(predicted_margin,predicted_total,variance_multiplier(row[2]))
                    margin_errors[alpha].append(abs(predicted_margin-row[6]))
                    total_errors[alpha].append(abs(predicted_total-row[7]))
                    brier_errors[alpha].append((predicted_win-row[8])**2)
            folds.append({'fold':fold_index+1,'train_rows':len(train_rows),'validation_rows':len(validation)})

        if not folds:
            raise RuntimeError('not enough chronological rows for adaptive walk-forward validation')
        baseline_margin=statistics.fmean(margin_errors[0.0])
        baseline_total=statistics.fmean(total_errors[0.0])
        baseline_brier=statistics.fmean(brier_errors[0.0])
        margin_candidates=[
            alpha for alpha in self._alphas
            if statistics.fmean(brier_errors[alpha])<=baseline_brier+max_brier_degradation
        ]
        margin_alpha=min(
            margin_candidates,
            key=lambda alpha:(statistics.fmean(margin_errors[alpha]),statistics.fmean(brier_errors[alpha]),alpha),
        )
        total_alpha=min(
            self._alphas,
            key=lambda alpha:(statistics.fmean(total_errors[alpha]),alpha),
        )
        adaptive_margin=statistics.fmean(margin_errors[margin_alpha])
        adaptive_total=statistics.fmean(total_errors[total_alpha])
        adaptive_brier=statistics.fmean(brier_errors[margin_alpha])
        activated=(
            adaptive_margin<=baseline_margin and adaptive_total<=baseline_total and
            adaptive_brier<=baseline_brier+max_brier_degradation and
            (adaptive_margin<baseline_margin-1e-6 or adaptive_total<baseline_total-1e-6)
        )
        walkforward_passed=bool(activated)
        incumbent=self.database.one(
            "SELECT version,created_at,artifact_json FROM model_versions "
            "WHERE model_type='adaptive_factor' AND status='active' "
            "ORDER BY created_at DESC LIMIT 1"
        )
        prospective_count=self._prospective_games_since_incumbent(incumbent) if incumbent else None
        head_to_head=None
        if incumbent is not None:
            # A challenger may replace a live incumbent only if (1) it passes the
            # walk-forward gates above, (2) the incumbent has produced at least 12
            # real post-activation pregame forecasts, and (3) a time-honest replay
            # of the challenger recipe -- fitted only on games that kicked off
            # before the first post-incumbent game -- beats the incumbent on those
            # settled live games under the same gates the prospective experiment
            # loop uses (Brier gain >= 0.0015 on the simulation-consistent
            # probability, winners >= incumbent, margin/total MAE within 0.10,
            # positive Brier in >= 60% of weeks, >= 24 games over >= 2 weeks).
            activated=False
            if walkforward_passed and prospective_count is not None and prospective_count>=12:
                head_to_head=self._prospective_head_to_head(
                    rows,incumbent,margin_alpha,total_alpha,
                    iterations=fold_iterations,learning_rate=learning_rate,l2=l2,
                )
                activated=bool(head_to_head.get('passed'))
            else:
                head_to_head={'passed':False,'reason':'walkforward_gate_failed' if not walkforward_passed else 'insufficient_prospective_incumbent_forecasts'}

        AdaptiveFactorTrainer._last_excluded={}
        mn,mm,ms,mi,mc,_=self._factor_bundle(
            rows,margin_factor_signals,6,'expected_margin',
            iterations=iterations,learning_rate=learning_rate,l2=l2,
            dimension='margin',robust=True,
        )
        tn,tm,ts,ti,tc,_=self._factor_bundle(
            rows,total_factor_signals,7,'expected_total',
            iterations=iterations,learning_rate=learning_rate,l2=l2,
            dimension='total',robust=True,
        )
        excluded_low_support=dict(AdaptiveFactorTrainer._last_excluded)
        model_id=str(uuid.uuid4())
        version=f'adaptive-factors-{utc_now().replace(":","").replace("-","").replace(".","")}'
        factor_memory={
            'margin':self._memory(mc,rows,margin_factor_signals),
            'total':self._memory(tc,rows,total_factor_signals),
        }
        artifact={
            'base_version':BaselineFootballModel.version,
            'margin_means':mm,'margin_scales':ms,'margin_intercept':mi,'margin_corrections':mc,'margin_alpha':margin_alpha,
            'total_means':tm,'total_scales':ts,'total_intercept':ti,'total_corrections':tc,'total_alpha':total_alpha,
            'factor_memory':factor_memory,
            'signal_clip':self.SIGNAL_CLIP,
            'masked_historical_signals':{k:list(v) for k,v in self.NOT_PROVABLY_PREGAME_HISTORICAL.items()},
            'excluded_low_support':excluded_low_support,
        }
        metrics={
            'training_fingerprint':fingerprint,
            'validation_method':'expanding_walkforward_interpretable_factor_residual_v3_simprob',
            'probability_path':'poisson_gamma_calibrated_v2_exact_nb_strata',
            'walkforward_gate_passed':walkforward_passed,
            'prospective_head_to_head':head_to_head,
            'training_recency_half_life_seasons':6.0,
            'walkforward_folds':folds,
            'adaptive_margin_mae':adaptive_margin,'baseline_margin_mae':baseline_margin,
            'adaptive_total_mae':adaptive_total,'baseline_total_mae':baseline_total,
            'adaptive_brier':adaptive_brier,'baseline_brier':baseline_brier,
            'margin_alpha':margin_alpha,'total_alpha':total_alpha,
            'base_anchor':BaselineFootballModel.version,
            'prospective_gate_required_games':12 if incumbent is not None else 0,
            'prospective_games_since_incumbent':prospective_count,
            'prospective_gate_passed':incumbent is None or (prospective_count is not None and prospective_count>=12),
            'validation_provenance':'historical_replay_plus_live_not_guaranteed_prospective',
        }
        with self.database.transaction() as con:
            if activated:
                con.execute("UPDATE model_versions SET status='retired' WHERE status='active' AND model_type='adaptive_factor'")
            con.execute('''INSERT INTO model_versions(model_id,version,model_type,status,created_at,artifact_json,metrics_json,training_rows,validation_rows,promotion_eligible)
                           VALUES(?,?,?,?,?,?,?,?,?,?)''',(
                model_id,version,'adaptive_factor','active' if activated else 'candidate',
                utc_now(),canonical_json(artifact),canonical_json(metrics),len(rows),
                sum(fold['validation_rows'] for fold in folds),int(activated),
            ))
            if activated:
                con.execute(
                    "UPDATE model_versions SET approved_by=?,promoted_at=? WHERE model_id=?",
                    ('odin-auto-walkforward' if incumbent is None else 'odin-auto-walkforward+prospective-h2h',utc_now(),model_id),
                )
        return AdaptiveFactorTrainingResult(
            model_id,version,len(rows),sum(fold['validation_rows'] for fold in folds),
            adaptive_margin,baseline_margin,adaptive_total,baseline_total,
            adaptive_brier,baseline_brier,margin_alpha,total_alpha,activated,False,
        )


class ModelRegistry:
    def __init__(self, database: Database):
        self.database=database

    def promote(self, model_id: str, *, approved_by: str) -> None:
        row=self.database.one('SELECT * FROM model_versions WHERE model_id=?',(model_id,))
        if row is None:
            raise ValueError('model not found')
        if not int(row['promotion_eligible']):
            raise RuntimeError('candidate has not passed promotion gates')
        if not approved_by.strip():
            raise ValueError('approved_by is required')
        with self.database.transaction() as con:
            con.execute("UPDATE model_versions SET status='retired' WHERE status='active' AND model_type!='adaptive_factor'")
            con.execute("UPDATE model_versions SET status='active',approved_by=?,promoted_at=? WHERE model_id=?",(approved_by,utc_now(),model_id))

    def active_model(self):
        row=self.database.one("SELECT * FROM model_versions WHERE status='active' AND model_type='adaptive_factor' ORDER BY created_at DESC LIMIT 1")
        if row is not None:
            artifact=json.loads(row['artifact_json'])
            return AdaptiveFootballModel(learning_version=str(row['version']),**artifact)
        row=self.database.one("SELECT * FROM model_versions WHERE status='active' ORDER BY promoted_at DESC LIMIT 1")
        if row is None:
            return BaselineFootballModel()
        artifact=json.loads(row['artifact_json'])
        if row['model_type']=='learned_margin':
            return LearnedFootballModel(version=str(row['version']),**artifact)
        if row['model_type']=='learned_structural':
            return LearnedStructuralModel(version=str(row['version']),**artifact)
        raise RuntimeError(f"unsupported active model type {row['model_type']}")
