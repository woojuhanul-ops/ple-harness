#!/usr/bin/env python3
"""PLE Agent Harness — 비용 거버너 (설계확정 §4의 실체화, 2026-12-12).

1급 부품: 하네스 본체보다 먼저 세운다. 역할은 넷이다.
  1. 실행별 비용 기록 — 모델 호출마다 (모델·단계·토큰) 을 대회 고정 단가로 환산해
     JSONL 장부에 append한다. 이 장부가 점수-비용 파레토의 비용 축 원자료다.
  2. 과제당 상한 — 과제 지출이 상한에 닿으면 BudgetExhausted로 강제 중지한다.
  3. 단계별 재시도 상한 — 단계마다 재시도 횟수를 세어 상한을 넘기면 막는다.
  4. 시간 예산 — 과제 벽시계 예산을 넘기면 time_exhausted()가 True가 된다.
     하네스는 이를 기본 동작으로 폴링해 강제 종료하되, 제출은 포기하지 않는다.

설계 규칙 (설계확정 §4 승계): 예산이 degrade 임계 (기본 80%) 를 넘으면 거버너가
degraded를 올려 "검증 패스부터 줄이라"는 신호를 낸다 — 제출 자체는 막지 않는다.
강제 중지 (상한 도달) 후에도 하네스는 가정을 명시한 부분 답을 제출해야 한다.

수치 임계의 지위: 기본값 (과제당 $11 · degrade 0.8) 은 시뮬레이션 모형값 구간
($6~11/과제) 에서 잡은 잠정값이다. 설계 확정 조건대로, 공개 29개 실측
(계획표 단계 3) 이 나오면 그 수치로 다시 박는다 — 코드가 아니라 설정으로 바꾼다.

단가표: 대회 고정 단가 (USD/100만 토큰) — index_models.md (2026-12-09, 주최 공시).
프로모션가와 무관하게 대회 기간 중 고정이다.

사용:
  from cost_governor import CostGovernor, BudgetExhausted
  gov = CostGovernor(task_id="lv-cable-sizing", ledger_path="측정/cost_ledger.jsonl")
  gov.charge("solve", input_tokens=12000, output_tokens=3400)
  if gov.state()["degraded"]: ...  # 검증 패스 축소
  gov.close("submitted")

자기 시험 (ADRV 원칙 1 — 한 줄 실행):
  python3 cost_governor.py --self-test
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

# 대회 고정 단가: model_api -> (입력, 출력, 캐시) USD per 1M tokens. None = 캐시 없음.
PRICES = {
    "google-cloud/gemini-4-carbon": (4.00, 20.00, 0.20),
    "google-cloud/gemini-4-neon": (3.00, 15.00, 0.15),
    "google-cloud/gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "google-cloud/gemini-4-argon": (4.00, 20.00, 0.20),
    "google-cloud/gemini-3.8-flash": (1.50, 7.50, 0.15),
    "google-cloud/gemini-3.1-pro-preview": (2.00, 12.00, 0.20),
    "google-cloud/gemma-4-26b": (0.15, 0.60, 0.015),
    "google-cloud/claude-opus-5-5": (4.00, 20.00, 0.20),
    "google-cloud/gpt-oss-120b": (0.09, 0.36, None),
    "google-cloud/glm-5.2": (1.40, 4.40, 0.14),
    "google-cloud/llama-4-maverick": (0.35, 1.15, None),
}

DEFAULT_MODEL = "google-cloud/claude-opus-5-5"
DEFAULT_TASK_BUDGET_USD = 11.00      # 잠정 — 단계 3 실측으로 재고정 (모듈 머리말 참조)
DEFAULT_DEGRADE_FRACTION = 0.80      # 이 비율을 넘으면 검증 패스 축소 신호
DEFAULT_TIME_BUDGET_S = 360 * 60     # dev_set 과제 제한 360분의 벽시계 상한
DEFAULT_STAGE_RETRY_CAPS = {"extract": 2, "spec": 2, "solve": 3, "verify": 2, "submit": 1}


class BudgetExhausted(Exception):
    """과제당 예산 상한 도달 — 하네스는 부분 답 제출로 전환해야 한다."""


class RetryCapExceeded(Exception):
    """단계별 재시도 상한 도달."""


class CostGovernor:
    def __init__(self, task_id, model_api=DEFAULT_MODEL, task_budget_usd=DEFAULT_TASK_BUDGET_USD,
                 time_budget_s=DEFAULT_TIME_BUDGET_S, degrade_fraction=DEFAULT_DEGRADE_FRACTION,
                 stage_retry_caps=None, ledger_path=None, run_id=None):
        if model_api not in PRICES:
            raise ValueError(f"unknown model_api: {model_api}")
        self.task_id = task_id
        self.model_api = model_api
        self.task_budget = float(task_budget_usd)
        self.time_budget_s = float(time_budget_s)
        self.degrade_fraction = float(degrade_fraction)
        self.retry_caps = dict(stage_retry_caps or DEFAULT_STAGE_RETRY_CAPS)
        self.ledger_path = ledger_path
        self.run_id = run_id or time.strftime("%Y%m%dT%H%M%S")
        self.started = time.time()
        self.spent = 0.0
        self.calls = 0
        self.retries = {}
        self._closed = False
        self._log({"event": "open", "task_id": task_id, "model_api": model_api,
                   "task_budget_usd": self.task_budget, "time_budget_s": self.time_budget_s,
                   "degrade_fraction": self.degrade_fraction})

    # -- 내부 ------------------------------------------------------------
    def _log(self, rec):
        rec = {"ts": round(time.time(), 3), "run_id": self.run_id, **rec}
        if self.ledger_path:
            os.makedirs(os.path.dirname(os.path.abspath(self.ledger_path)), exist_ok=True)
            with open(self.ledger_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    # -- 회계 ------------------------------------------------------------
    def charge(self, stage, input_tokens=0, output_tokens=0, cache_tokens=0, model_api=None):
        """모델 호출 1건을 회계에 올리고 그 비용(USD)을 돌려준다. 상한 도달 시 BudgetExhausted."""
        if self._closed:
            raise RuntimeError("governor already closed")
        model = model_api or self.model_api
        if model not in PRICES:
            raise ValueError(f"unknown model_api: {model}")
        pin, pout, pcache = PRICES[model]
        cost = (input_tokens * pin + output_tokens * pout +
                (cache_tokens * (pcache or 0.0))) / 1_000_000.0
        self.spent += cost
        self.calls += 1
        self._log({"event": "charge", "task_id": self.task_id, "stage": stage, "model_api": model,
                   "input_tokens": input_tokens, "output_tokens": output_tokens,
                   "cache_tokens": cache_tokens, "cost_usd": round(cost, 6),
                   "spent_usd": round(self.spent, 6)})
        if self.spent >= self.task_budget:
            self._log({"event": "budget_exhausted", "task_id": self.task_id,
                       "spent_usd": round(self.spent, 6)})
            raise BudgetExhausted(
                f"task {self.task_id}: spent ${self.spent:.4f} >= budget ${self.task_budget:.2f}")
        return cost

    # -- 재시도 ----------------------------------------------------------
    def begin_attempt(self, stage):
        """단계 시도를 1회 셈한다. 상한을 넘으면 RetryCapExceeded."""
        n = self.retries.get(stage, 0) + 1
        self.retries[stage] = n
        cap = self.retry_caps.get(stage)
        if cap is not None and n > cap + 1:  # 최초 1회 + 재시도 cap회
            self._log({"event": "retry_cap", "task_id": self.task_id, "stage": stage, "attempts": n})
            raise RetryCapExceeded(f"stage {stage}: attempt {n} exceeds 1+{cap}")
        return n

    # -- 상태 ------------------------------------------------------------
    def elapsed_s(self):
        return time.time() - self.started

    def time_exhausted(self):
        return self.elapsed_s() >= self.time_budget_s

    def state(self):
        return {"task_id": self.task_id, "model_api": self.model_api,
                "spent_usd": round(self.spent, 6), "budget_usd": self.task_budget,
                "remaining_usd": round(self.task_budget - self.spent, 6),
                "degraded": self.spent >= self.task_budget * self.degrade_fraction,
                "exhausted": self.spent >= self.task_budget,
                "elapsed_s": round(self.elapsed_s(), 2), "time_exhausted": self.time_exhausted(),
                "calls": self.calls, "retries": dict(self.retries)}

    def close(self, status):
        if self._closed:
            return self.state()
        self._closed = True
        st = self.state()
        self._log({"event": "close", "status": status, **st})
        return st


def _self_test():
    import tempfile
    tmp = tempfile.mkdtemp(prefix="govtest_")
    ledger = os.path.join(tmp, "ledger.jsonl")
    gov = CostGovernor(task_id="self-test", task_budget_usd=1.00, time_budget_s=3600,
                       ledger_path=ledger)
    # Opus 5.5: 100k in + 10k out = 0.4 + 0.2 = $0.60 -> 아직 degrade 전 (0.8 미만)
    c = gov.charge("solve", input_tokens=100_000, output_tokens=10_000)
    assert abs(c - 0.60) < 1e-9, c
    assert not gov.state()["degraded"]
    # 50k in = $0.20 -> 누적 $0.80 -> degrade 신호
    gov.charge("verify", input_tokens=50_000)
    assert gov.state()["degraded"], gov.state()
    # 재시도 상한: verify cap 2 -> 최초+2 = 3회까지, 4회째 차단
    gov.begin_attempt("verify"); gov.begin_attempt("verify"); gov.begin_attempt("verify")
    try:
        gov.begin_attempt("verify"); raise AssertionError("retry cap not enforced")
    except RetryCapExceeded:
        pass
    # 예산 상한: $0.30 추가 -> $1.10 >= $1.00 -> BudgetExhausted
    try:
        gov.charge("solve", input_tokens=75_000); raise AssertionError("budget not enforced")
    except BudgetExhausted:
        pass
    st = gov.close("partial-submitted")
    lines = open(ledger, encoding="utf-8").read().strip().split("\n")
    events = [json.loads(x)["event"] for x in lines]
    assert events[0] == "open" and "budget_exhausted" in events and events[-1] == "close", events
    # 시간 예산: 0초 예산이면 즉시 소진 판정
    g2 = CostGovernor(task_id="t", time_budget_s=0)
    assert g2.time_exhausted()
    print(f"SELF-TEST PASS — spent ${st['spent_usd']}, calls {st['calls']}, "
          f"ledger {len(lines)} lines, events {events}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="PLE cost governor")
    ap.add_argument("--self-test", action="store_true", help="stop-rule self test")
    args = ap.parse_args()
    if args.self_test:
        sys.exit(_self_test())
    ap.print_help()
