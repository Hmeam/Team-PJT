"""
노후 생활 시뮬레이션 및 생애주기 자산계획 계산 모듈.
생활비 기준과 항목 비율은 config.py에서 가져온다.
"""

import logging

import config
import returns_calc

logger = logging.getLogger(__name__)


def simulate_living(
    monthly_pension_present: float,
    monthly_pension_nominal: float | None = None,
) -> dict:
    """
    월 예상 연금액(오늘 가치)을 노후 적정생활비 항목에 우선순위대로 배분해
    항목별 충족률, 생활 등급, 최소생활비 대비 비율, 적정생활비까지 부족액을 계산한다.
    """
    pension_present = max(0.0, float(monthly_pension_present))
    pension_nominal = (
        max(0.0, float(monthly_pension_nominal))
        if monthly_pension_nominal is not None
        else pension_present
    )

    min_cost = config.MIN_LIVING_COST
    adequate_cost = config.ADEQUATE_LIVING_COST

    # 등급 판정
    if pension_present < min_cost:
        grade = "최소 미달"
    elif pension_present < adequate_cost:
        grade = "최소 생활"
    else:
        grade = "적정 이상"

    min_living_ratio_pct = round((pension_present / min_cost) * 100, 1) if min_cost > 0 else 0.0
    adequate_living_ratio_pct = round((pension_present / adequate_cost) * 100, 1) if adequate_cost > 0 else 0.0
    shortfall_to_adequate = max(0, round(adequate_cost - pension_present))
    surplus_amount = max(0, round(pension_present - adequate_cost))

    # 우선순위대로 적정생활비 항목 채우기
    ordered_items = sorted(config.LIVING_EXPENSE_ITEMS, key=lambda x: x["priority"])
    remaining = pension_present
    items_result = []

    for idx, item in enumerate(ordered_items):
        # 마지막 항목에서 반올림 오차 보정해 총합이 adequate_cost와 일치하도록 처리
        if idx < len(ordered_items) - 1:
            target_amount = round(adequate_cost * item["ratio"])
        else:
            already_sum = sum(x["target_amount"] for x in items_result)
            target_amount = max(0, adequate_cost - already_sum)

        allocated = min(remaining, float(target_amount))
        remaining = max(0.0, remaining - allocated)

        fulfillment_pct = round((allocated / target_amount) * 100, 1) if target_amount > 0 else 100.0
        shortfall = max(0, round(target_amount - allocated))

        items_result.append(
            {
                "key": item["key"],
                "label": item["label"],
                "priority": item["priority"],
                "ratio_pct": round(item["ratio"] * 100, 2),
                "target_amount": target_amount,
                "covered_amount": round(allocated),
                "shortfall_amount": shortfall,
                "fulfillment_pct": fulfillment_pct,
            }
        )

    cautions = []
    if grade == "최소 미달":
        cautions.append(
            f"예상 연금({round(pension_present):,}원)이 노후 최소생활비({min_cost:,}원)에 미달해 추가 노후 자산 준비가 필요합니다."
        )

    result = {
        "monthly_pension_present": round(pension_present),
        "monthly_pension_nominal": round(pension_nominal),
        "min_living_cost": min_cost,
        "adequate_living_cost": adequate_cost,
        "grade": grade,
        "min_living_ratio_pct": min_living_ratio_pct,
        "adequate_living_ratio_pct": adequate_living_ratio_pct,
        "shortfall_to_adequate": shortfall_to_adequate,
        "surplus_amount": surplus_amount,
        "items": items_result,
        "cautions": cautions,
    }
    logger.info(
        "[CALC] 생활 시뮬레이션 완료: pension_present=%d, grade=%s, min_ratio=%.1f%%, shortfall=%d",
        result["monthly_pension_present"],
        grade,
        min_living_ratio_pct,
        shortfall_to_adequate,
    )
    return result


def _simulate_trajectory(
    current_age: int,
    retire_age: int,
    life_expectancy: int,
    current_assets: float,
    monthly_saving: float,
    portfolio_annual_return: float,
    target_monthly_living: float,
    monthly_pension_present: float,
    inflation_rate: float,
    crisis_shock_rate: float = 0.0,
) -> tuple[list[dict], int | None, float]:
    """월 단위 자산 추이를 계산하고 (연도별 타임라인, 소진 나이, 최종 명목 잔액)을 반환한다."""
    monthly_return = (1.0 + portfolio_annual_return) ** (1.0 / 12.0) - 1.0
    total_years = max(0, life_expectancy - current_age)
    retire_shock_month = max(1, (retire_age - current_age) * 12 + 1)
    shock_applied = False

    balance_nominal = float(current_assets)
    depletion_age = None
    depleted = balance_nominal <= 0 and total_years > 0

    def _phase_for_age(age: int) -> str:
        if age < retire_age:
            return "축적기"
        if age < config.PENSION_START_AGE:
            return "은퇴공백기"
        return "연금수령기"

    timeline = [
        {
            "age": current_age,
            "balance_nominal": round(max(0.0, balance_nominal)),
            "balance_present": round(max(0.0, balance_nominal)),
            "phase": _phase_for_age(current_age),
        }
    ]

    for m in range(1, total_years * 12 + 1):
        age_float = current_age + (m - 1) / 12.0
        age_int = int(age_float)
        inflation_factor = (1.0 + inflation_rate) ** (m / 12.0)

        if not depleted:
            if crisis_shock_rate < 0 and not shock_applied and m == retire_shock_month:
                balance_nominal *= max(0.0, 1.0 + crisis_shock_rate)
                shock_applied = True

            balance_nominal *= 1.0 + monthly_return
            if age_int < retire_age:
                # 은퇴 전: 오늘 가치 기준 월 저축액에 물가 반영해 적립
                balance_nominal += monthly_saving * inflation_factor
            else:
                # 은퇴 후: 65세 전은 연금 0, 65세 이후는 연금 수령 후 부족분 인출
                pension_now = (
                    monthly_pension_present * inflation_factor
                    if age_int >= config.PENSION_START_AGE
                    else 0.0
                )
                living_now = target_monthly_living * inflation_factor
                net_withdrawal = max(0.0, living_now - pension_now)
                balance_nominal -= net_withdrawal

            if balance_nominal <= 0:
                balance_nominal = 0.0
                depleted = True
                if depletion_age is None:
                    depletion_age = int(current_age + m / 12.0)

        # 매년 생일(12개월마다) 잔액 기록
        if m % 12 == 0:
            age_year = current_age + (m // 12)
            balance_present = balance_nominal / inflation_factor if inflation_factor > 0 else balance_nominal
            timeline.append(
                {
                    "age": age_year,
                    "balance_nominal": round(balance_nominal),
                    "balance_present": round(balance_present),
                    "phase": _phase_for_age(age_year),
                }
            )

    return timeline, depletion_age, balance_nominal


def plan_lifecycle(
    current_age: int,
    retire_age: int,
    life_expectancy: int = config.DEFAULT_LIFE_EXPECTANCY,
    current_assets: float = 0.0,
    monthly_saving: float = 0.0,
    weights: dict[str, float] | None = None,
    target_monthly_living: float = config.ADEQUATE_LIVING_COST,
    monthly_pension_present: float = 0.0,
    inflation_rate: float = config.DEFAULT_INFLATION_RATE,
    asset_returns_data: dict | None = None,
    crisis: bool = False,
) -> dict:
    """
    생애주기 자산계획 시뮬레이션을 수행한다.
    포트폴리오 가중평균 수익률로 은퇴 전 축적 및 은퇴 후(60~65세 공백 포함) 인출을 계산하고,
    기대수명까지 자산이 소진되지 않기 위해 필요한 최소 월 저축액을 산출한다.
    """
    if weights is None:
        weights = {"deposit": 40.0, "bond": 20.0, "stock": 40.0}

    if asset_returns_data is None:
        asset_returns_data = returns_calc.get_asset_returns()

    assets_info = asset_returns_data["assets"]
    asset_keys = ["deposit", "bond", "stock"]

    # 비중 합계 정규화 (100% 기준)
    raw_sum = sum(max(0.0, float(weights.get(k, 0.0))) for k in asset_keys)
    norm_weights = (
        {k: max(0.0, float(weights.get(k, 0.0))) / raw_sum for k in asset_keys}
        if raw_sum > 0
        else {"deposit": 0.4, "bond": 0.2, "stock": 0.4}
    )

    portfolio_annual_return = sum(
        norm_weights[k] * assets_info[k]["cagr"] for k in asset_keys
    )

    timeline, depletion_age, final_balance_nominal = _simulate_trajectory(
        current_age=current_age,
        retire_age=retire_age,
        life_expectancy=life_expectancy,
        current_assets=current_assets,
        monthly_saving=monthly_saving,
        portfolio_annual_return=portfolio_annual_return,
        target_monthly_living=target_monthly_living,
        monthly_pension_present=monthly_pension_present,
        inflation_rate=inflation_rate,
    )

    # 목표(기대수명까지 자산 >= 0 유지) 달성에 필요한 최소 월 저축액 이분 탐색
    if current_age >= retire_age:
        required_monthly_saving = 0
    else:
        _, dep_zero, _ = _simulate_trajectory(
            current_age, retire_age, life_expectancy, current_assets, 0.0,
            portfolio_annual_return, target_monthly_living, monthly_pension_present, inflation_rate,
        )
        if dep_zero is None:
            required_monthly_saving = 0
        else:
            low, high = 0.0, 20_000_000.0
            for _ in range(40):
                mid = (low + high) / 2.0
                _, dep_mid, _ = _simulate_trajectory(
                    current_age, retire_age, life_expectancy, current_assets, mid,
                    portfolio_annual_return, target_monthly_living, monthly_pension_present, inflation_rate,
                )
                if dep_mid is None:
                    high = mid
                else:
                    low = mid
            required_monthly_saving = round(high / 1000.0) * 1000  # 1,000원 단위 올림/반올림

    retire_entry = next((x for x in timeline if x["age"] == retire_age), timeline[-1])
    final_entry = timeline[-1]

    # 연금 공백 기간(예: 60~65세) 동안 쓰는 생활비 총액 (오늘 가치)
    gap_start_age = max(current_age, retire_age)
    gap_end_age = min(life_expectancy, config.PENSION_START_AGE)
    gap_years = max(0, gap_end_age - gap_start_age)
    gap_period_spending_present = round(gap_years * 12 * target_monthly_living)

    cautions = ["과거 수익률은 미래 수익을 보장하지 않음"]
    if asset_returns_data.get("has_temp"):
        cautions.append("일부 자산에 임시 수익률이 적용되었습니다.")
    if depletion_age is not None:
        cautions.append(
            f"현재 계획으로는 {depletion_age}세에 자산이 소진됩니다. 기대수명({life_expectancy}세)까지 유지하려면 월 약 {required_monthly_saving:,}원 저축이 필요합니다."
        )

    crisis_data = None
    if crisis:
        mdd_info = asset_returns_data.get("mdd") or returns_calc.get_asset_mdd()
        stock_mdd_pct = mdd_info.get("stock", {}).get("mdd_pct") or 0.0
        # 예금 0%, 채권은 금리 데이터라 MDD 미산출(감소 없음), 주식 MDD만 적용
        shock_rate = norm_weights["stock"] * (stock_mdd_pct / 100.0)

        crisis_timeline, crisis_depletion_age, _ = _simulate_trajectory(
            current_age=current_age,
            retire_age=retire_age,
            life_expectancy=life_expectancy,
            current_assets=current_assets,
            monthly_saving=monthly_saving,
            portfolio_annual_return=portfolio_annual_return,
            target_monthly_living=target_monthly_living,
            monthly_pension_present=monthly_pension_present,
            inflation_rate=inflation_rate,
            crisis_shock_rate=shock_rate,
        )
        crisis_final_entry = crisis_timeline[-1]

        retire_loss_present = round(retire_entry["balance_present"] * abs(shock_rate))
        retire_loss_nominal = round(retire_entry["balance_nominal"] * abs(shock_rate))

        if depletion_age is None and crisis_depletion_age is None:
            depletion_diff_years = 0
        elif depletion_age is None and crisis_depletion_age is not None:
            depletion_diff_years = life_expectancy - crisis_depletion_age
        elif depletion_age is not None and crisis_depletion_age is None:
            depletion_diff_years = 0
        else:
            depletion_diff_years = depletion_age - crisis_depletion_age

        cautions.append(
            "위기 시나리오에서는 예금 0%, 채권은 금리 데이터라 MDD를 알 수 없어 감소 없음으로 처리했습니다."
        )

        crisis_data = {
            "enabled": True,
            "shock_rate_pct": round(shock_rate * 100, 2),
            "stock_mdd_pct": stock_mdd_pct,
            "retire_loss_present": retire_loss_present,
            "retire_loss_nominal": retire_loss_nominal,
            "depletion_age_diff_years": depletion_diff_years,
            "normal": {
                "depletion_age": depletion_age,
                "final_balance_present": final_entry["balance_present"],
                "timeline": timeline,
            },
            "crisis": {
                "depletion_age": crisis_depletion_age,
                "final_balance_present": crisis_final_entry["balance_present"],
                "final_balance_nominal": crisis_final_entry["balance_nominal"],
                "timeline": crisis_timeline,
            },
        }

    result = {
        "current_age": current_age,
        "retire_age": retire_age,
        "life_expectancy": life_expectancy,
        "pension_start_age": config.PENSION_START_AGE,
        "portfolio_return_pct": round(portfolio_annual_return * 100, 2),
        "weights_pct": {k: round(norm_weights[k] * 100, 1) for k in asset_keys},
        "has_temp_returns": asset_returns_data.get("has_temp", False),
        "depletion_age": depletion_age,
        "gap_years": gap_years,
        "gap_period_spending_present": gap_period_spending_present,
        "at_retire_balance_nominal": retire_entry["balance_nominal"],
        "at_retire_balance_present": retire_entry["balance_present"],
        "final_balance_nominal": final_entry["balance_nominal"],
        "final_balance_present": final_entry["balance_present"],
        "required_monthly_saving": required_monthly_saving,
        "timeline": timeline,
        "crisis_enabled": bool(crisis),
        "crisis_comparison": crisis_data,
        "cautions": cautions,
    }
    logger.info(
        "[CALC] 생애주기 자산계획 완료: age=%d->%d(기대수명 %d), return=%.2f%%, depletion=%s, req_saving=%d",
        current_age,
        retire_age,
        life_expectancy,
        result["portfolio_return_pct"],
        depletion_age,
        required_monthly_saving,
    )
    return result
