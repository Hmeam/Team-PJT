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
    norm_weights: dict[str, float],
    asset_cagrs: dict[str, float],
    target_monthly_living: float,
    monthly_pension_present: float,
    inflation_rate: float,
    stock_crisis_mdd_rate: float = 0.0,
    post_retire_cagr: float | None = None,
) -> tuple[list[dict], int | None, float, int]:
    """리밸런싱 없이 자산별로 따로 굴려 (연도별 타임라인, 소진 나이, 최종 명목 잔액, 소진 후 부족액 현재가치)을 반환한다."""
    asset_keys = list(norm_weights.keys())
    monthly_returns = {k: (1.0 + asset_cagrs[k]) ** (1.0 / 12.0) - 1.0 for k in asset_keys}
    post_retire_monthly_return = (
        (1.0 + post_retire_cagr) ** (1.0 / 12.0) - 1.0
        if post_retire_cagr is not None
        else None
    )
    total_years = max(0, life_expectancy - current_age)
    retire_shock_month = max(1, (retire_age - current_age) * 12 + 1)
    shock_applied = False

    balances_nominal = {k: float(current_assets) * norm_weights[k] for k in asset_keys}
    total_nominal = sum(balances_nominal.values())
    depletion_age = None
    depleted = False
    shortfall_present_acc = 0.0

    def _phase_for_age(age: int) -> str:
        if age < retire_age:
            return "축적기"
        if age < config.PENSION_START_AGE:
            return "은퇴공백기"
        return "연금수령기"

    def _present_breakdown(bals: dict[str, float], inf_factor: float) -> tuple[int, dict[str, int]]:
        tot_nom = sum(bals.values())
        tot_pres = round(tot_nom / inf_factor) if inf_factor > 0 else round(tot_nom)
        pres_map = {}
        acc = 0
        for idx, k in enumerate(asset_keys):
            if idx < len(asset_keys) - 1:
                v = round((bals[k] / inf_factor) if inf_factor > 0 else bals[k])
                pres_map[k] = max(0, v)
                acc += pres_map[k]
            else:
                pres_map[k] = max(0, tot_pres - acc)
        return tot_pres, pres_map

    def _living_breakdown(age_y: int, is_depleted: bool) -> dict:
        if age_y < retire_age:
            return {"monthly_living_present": 0, "monthly_pension_present": 0, "monthly_asset_withdrawal_present": 0}
        pen_p = round(monthly_pension_present) if age_y >= config.PENSION_START_AGE else 0
        liv_p = round(target_monthly_living)
        wdr_p = 0 if is_depleted else max(0, liv_p - pen_p)
        return {
            "monthly_living_present": liv_p,
            "monthly_pension_present": pen_p,
            "monthly_asset_withdrawal_present": wdr_p,
        }

    init_pres, init_map = _present_breakdown(balances_nominal, 1.0)
    timeline = [
        {
            "age": current_age,
            "balance_nominal": round(max(0.0, total_nominal)),
            "balance_present": max(0, init_pres),
            "asset_balances_present": init_map,
            "phase": _phase_for_age(current_age),
            **_living_breakdown(current_age, depleted),
        }
    ]

    for m in range(1, total_years * 12 + 1):
        age_float = current_age + (m - 1) / 12.0
        age_int = int(age_float)
        inflation_factor = (1.0 + inflation_rate) ** (m / 12.0)

        if not depleted:
            # 위기 시나리오: 은퇴 직후 주식 잔액에만 MDD 적용
            if stock_crisis_mdd_rate < 0 and not shock_applied and m == retire_shock_month:
                if "stock" in balances_nominal:
                    balances_nominal["stock"] *= max(0.0, 1.0 + stock_crisis_mdd_rate)
                shock_applied = True

            # 은퇴 전은 자산별 수익률, 은퇴 후는 보수적 수익률(채권 CAGR) 적용
            if age_int < retire_age or post_retire_monthly_return is None:
                for k in asset_keys:
                    balances_nominal[k] *= 1.0 + monthly_returns[k]
            else:
                for k in asset_keys:
                    balances_nominal[k] *= 1.0 + post_retire_monthly_return

            if age_int < retire_age:
                # 은퇴 전: 월 저축액을 비중대로 각 자산에 나눠 넣음
                saving_now = monthly_saving * inflation_factor
                for k in asset_keys:
                    balances_nominal[k] += saving_now * norm_weights[k]
            else:
                # 은퇴 후: 인출은 그 시점 자산 잔액 비율대로 나눠서 뺌
                pension_now = (
                    monthly_pension_present * inflation_factor
                    if age_int >= config.PENSION_START_AGE
                    else 0.0
                )
                living_now = target_monthly_living * inflation_factor
                net_withdrawal = max(0.0, living_now - pension_now)
                total_before = sum(balances_nominal.values())

                if net_withdrawal > 0:
                    if total_before <= 0:
                        shortfall_present_acc += net_withdrawal / inflation_factor
                    elif net_withdrawal >= total_before:
                        shortfall_present_acc += (net_withdrawal - total_before) / inflation_factor
                        for k in asset_keys:
                            balances_nominal[k] = 0.0
                    else:
                        for k in asset_keys:
                            share = balances_nominal[k] / total_before
                            balances_nominal[k] = max(0.0, balances_nominal[k] - net_withdrawal * share)

            total_nominal = sum(balances_nominal.values())
            if age_int >= retire_age and total_nominal <= 0:
                total_nominal = 0.0
                depleted = True
                if depletion_age is None:
                    depletion_age = int(current_age + m / 12.0)
        elif age_int >= retire_age:
            pension_pres = monthly_pension_present if age_int >= config.PENSION_START_AGE else 0.0
            shortfall_present_acc += max(0.0, target_monthly_living - pension_pres)

        if m % 12 == 0:
            age_year = current_age + (m // 12)
            tot_pres, pres_map = _present_breakdown(balances_nominal, inflation_factor)
            timeline.append(
                {
                    "age": age_year,
                    "balance_nominal": round(total_nominal),
                    "balance_present": tot_pres,
                    "asset_balances_present": pres_map,
                    "phase": _phase_for_age(age_year),
                    **_living_breakdown(age_year, depleted),
                }
            )

    return timeline, depletion_age, total_nominal, round(shortfall_present_acc)


def _rebalance_weights_for_age(age: int, user_weights: dict[str, float]) -> dict[str, float]:
    """100−나이 법칙(경험칙)에 따라 해당 나이의 목표 자산 비중을 계산한다."""
    target_stock = min(user_weights.get("stock", 0.0), max(0.0, (100.0 - float(age)) / 100.0))
    rem = max(0.0, 1.0 - target_stock)
    dep_w = user_weights.get("deposit", 0.0)
    bond_w = user_weights.get("bond", 0.0)
    dep_bond_sum = dep_w + bond_w
    if dep_bond_sum > 0:
        target_dep = rem * (dep_w / dep_bond_sum)
        target_bond = rem * (bond_w / dep_bond_sum)
    else:
        target_dep = rem * 0.5
        target_bond = rem * 0.5
    return {"deposit": target_dep, "bond": target_bond, "stock": target_stock}


def _simulate_rebalanced_trajectory(
    current_age: int,
    retire_age: int,
    life_expectancy: int,
    current_assets: float,
    monthly_saving: float,
    norm_weights: dict[str, float],
    asset_cagrs: dict[str, float],
    target_monthly_living: float,
    monthly_pension_present: float,
    inflation_rate: float,
    stock_crisis_mdd_rate: float = 0.0,
    post_retire_cagr: float | None = None,
) -> tuple[list[dict], int | None, float, int, int, int]:
    """매년 100−나이 법칙으로 리밸런싱하여 (타임라인, 소진 나이, 최종 명목 잔액, 부족액, 은퇴시총액, 은퇴시주식액)을 반환한다."""
    asset_keys = list(norm_weights.keys())
    monthly_returns = {k: (1.0 + asset_cagrs[k]) ** (1.0 / 12.0) - 1.0 for k in asset_keys}
    post_retire_monthly_return = (
        (1.0 + post_retire_cagr) ** (1.0 / 12.0) - 1.0
        if post_retire_cagr is not None
        else None
    )
    total_years = max(0, life_expectancy - current_age)
    retire_shock_month = max(1, (retire_age - current_age) * 12 + 1)
    shock_applied = False

    init_weights = _rebalance_weights_for_age(current_age, norm_weights)
    balances_nominal = {k: float(current_assets) * init_weights[k] for k in asset_keys}
    total_nominal = sum(balances_nominal.values())
    depletion_age = None
    depleted = False
    shortfall_present_acc = 0.0
    retire_total_present = round(total_nominal)
    retire_stock_present = round(balances_nominal.get("stock", 0.0))

    def _phase_for_age(age: int) -> str:
        if age < retire_age:
            return "축적기"
        if age < config.PENSION_START_AGE:
            return "은퇴공백기"
        return "연금수령기"

    def _present_val(nom: float, inf_factor: float) -> int:
        return round(nom / inf_factor) if inf_factor > 0 else round(nom)

    timeline = [
        {
            "age": current_age,
            "balance_nominal": round(max(0.0, total_nominal)),
            "balance_present": max(0, round(total_nominal)),
            "phase": _phase_for_age(current_age),
        }
    ]

    year_weights = init_weights
    for m in range(1, total_years * 12 + 1):
        age_float = current_age + (m - 1) / 12.0
        age_int = int(age_float)
        inflation_factor = (1.0 + inflation_rate) ** (m / 12.0)
        prev_inf_factor = (1.0 + inflation_rate) ** ((m - 1) / 12.0)

        if not depleted:
            if m % 12 == 1:
                year_weights = _rebalance_weights_for_age(age_int, norm_weights)
                tot_before_reb = sum(balances_nominal.values())
                for k in asset_keys:
                    balances_nominal[k] = tot_before_reb * year_weights[k]

            if m == retire_shock_month:
                retire_total_present = max(0, _present_val(sum(balances_nominal.values()), prev_inf_factor))
                retire_stock_present = max(0, _present_val(balances_nominal.get("stock", 0.0), prev_inf_factor))
                if stock_crisis_mdd_rate < 0 and not shock_applied:
                    if "stock" in balances_nominal:
                        balances_nominal["stock"] *= max(0.0, 1.0 + stock_crisis_mdd_rate)
                    shock_applied = True

            if age_int < retire_age or post_retire_monthly_return is None:
                for k in asset_keys:
                    balances_nominal[k] *= 1.0 + monthly_returns[k]
            else:
                for k in asset_keys:
                    balances_nominal[k] *= 1.0 + post_retire_monthly_return

            if age_int < retire_age:
                saving_now = monthly_saving * inflation_factor
                for k in asset_keys:
                    balances_nominal[k] += saving_now * year_weights[k]
            else:
                pension_now = (
                    monthly_pension_present * inflation_factor
                    if age_int >= config.PENSION_START_AGE
                    else 0.0
                )
                living_now = target_monthly_living * inflation_factor
                net_withdrawal = max(0.0, living_now - pension_now)
                total_before = sum(balances_nominal.values())

                if net_withdrawal > 0:
                    if total_before <= 0:
                        shortfall_present_acc += net_withdrawal / inflation_factor
                    elif net_withdrawal >= total_before:
                        shortfall_present_acc += (net_withdrawal - total_before) / inflation_factor
                        for k in asset_keys:
                            balances_nominal[k] = 0.0
                    else:
                        for k in asset_keys:
                            share = balances_nominal[k] / total_before
                            balances_nominal[k] = max(0.0, balances_nominal[k] - net_withdrawal * share)

            total_nominal = sum(balances_nominal.values())
            if age_int >= retire_age and total_nominal <= 0:
                total_nominal = 0.0
                depleted = True
                if depletion_age is None:
                    depletion_age = int(current_age + m / 12.0)
        elif age_int >= retire_age:
            pension_pres = monthly_pension_present if age_int >= config.PENSION_START_AGE else 0.0
            shortfall_present_acc += max(0.0, target_monthly_living - pension_pres)

        if m % 12 == 0:
            age_year = current_age + (m // 12)
            timeline.append(
                {
                    "age": age_year,
                    "balance_nominal": round(total_nominal),
                    "balance_present": max(0, _present_val(total_nominal, inflation_factor)),
                    "phase": _phase_for_age(age_year),
                }
            )

    return (
        timeline,
        depletion_age,
        total_nominal,
        round(shortfall_present_acc),
        retire_total_present,
        retire_stock_present,
    )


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

    asset_cagrs = {k: assets_info[k]["cagr"] for k in asset_keys}
    portfolio_annual_return = sum(
        norm_weights[k] * asset_cagrs[k] for k in asset_keys
    )

    post_retire_cagr = asset_cagrs[config.POST_RETIRE_RETURN]

    timeline, depletion_age, final_balance_nominal, normal_shortfall_present = _simulate_trajectory(
        current_age=current_age,
        retire_age=retire_age,
        life_expectancy=life_expectancy,
        current_assets=current_assets,
        monthly_saving=monthly_saving,
        norm_weights=norm_weights,
        asset_cagrs=asset_cagrs,
        target_monthly_living=target_monthly_living,
        monthly_pension_present=monthly_pension_present,
        inflation_rate=inflation_rate,
        post_retire_cagr=post_retire_cagr,
    )

    # 목표(기대수명까지 자산 >= 0 유지) 달성에 필요한 최소 월 저축액 이분 탐색
    if current_age >= retire_age:
        required_monthly_saving = 0
    else:
        _, dep_zero, _, _ = _simulate_trajectory(
            current_age, retire_age, life_expectancy, current_assets, 0.0,
            norm_weights, asset_cagrs, target_monthly_living, monthly_pension_present, inflation_rate,
            post_retire_cagr=post_retire_cagr,
        )
        if dep_zero is None:
            required_monthly_saving = 0
        else:
            low, high = 0.0, 20_000_000.0
            for _ in range(40):
                mid = (low + high) / 2.0
                _, dep_mid, _, _ = _simulate_trajectory(
                    current_age, retire_age, life_expectancy, current_assets, mid,
                    norm_weights, asset_cagrs, target_monthly_living, monthly_pension_present, inflation_rate,
                    post_retire_cagr=post_retire_cagr,
                )
                if dep_mid is None:
                    high = mid
                else:
                    low = mid
            required_monthly_saving = round(high / 1000.0) * 1000  # 1,000원 단위 올림/반올림

    retire_entry = next((x for x in timeline if x["age"] == retire_age), timeline[-1])
    final_entry = timeline[-1]
    retire_total_present = int(retire_entry["balance_present"])
    at_retire_asset_balances_present = dict(retire_entry["asset_balances_present"])

    # 은퇴 전까지 각 자산에 투입된 원금(오늘 가치)
    accum_months = max(0, retire_age - current_age) * 12
    total_principal_present = float(current_assets) + accum_months * float(monthly_saving)
    asset_principals_present = {}
    acc_prin = 0
    for idx, k in enumerate(asset_keys):
        if idx < len(asset_keys) - 1:
            p_amt = round(total_principal_present * norm_weights[k])
            asset_principals_present[k] = p_amt
            acc_prin += p_amt
        else:
            asset_principals_present[k] = max(0, round(total_principal_present) - acc_prin)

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

    # 은퇴 시점 실제 자산 비중(%) (리밸런싱 없이 둔 결과)
    initial_weights_pct = {k: round(norm_weights[k] * 100, 1) for k in asset_keys}
    at_retire_weights_pct = {}
    if retire_total_present > 0:
        acc_w = 0.0
        for idx, k in enumerate(asset_keys):
            if idx < len(asset_keys) - 1:
                w = round((at_retire_asset_balances_present[k] / retire_total_present) * 100.0, 1)
                at_retire_weights_pct[k] = w
                acc_w += w
            else:
                at_retire_weights_pct[k] = round(max(0.0, 100.0 - acc_w), 1)
    else:
        at_retire_weights_pct = dict(initial_weights_pct)

    def _build_sufficiency(
        dep_age: int | None,
        fin_present: int,
        shortfall_pres: int,
        check_tight: bool = False,
    ) -> dict:
        if dep_age is None:
            is_tight = bool(check_tight and fin_present < round(float(target_monthly_living) * 12))
            suffix = " (아슬아슬해요)" if is_tight else ""
            return {
                "is_sufficient": True,
                "is_tight": is_tight,
                "depletion_age": None,
                "final_balance_present": fin_present,
                "shortfall_present": 0,
                "label": f"✅ 충분 · {life_expectancy}세 잔액 {fin_present:,}원{suffix}",
            }
        return {
            "is_sufficient": False,
            "is_tight": False,
            "depletion_age": dep_age,
            "final_balance_present": fin_present,
            "shortfall_present": shortfall_pres,
            "label": f"❌ 부족 · {dep_age}세에 소진 · {life_expectancy}세까지 {shortfall_pres:,}원 모자라요",
        }

    crisis_data = None
    if crisis:
        mdd_info = asset_returns_data.get("mdd") or returns_calc.get_asset_mdd()
        stock_mdd_pct = mdd_info.get("stock", {}).get("mdd_pct") or 0.0
        stock_mdd_rate = stock_mdd_pct / 100.0

        crisis_timeline, crisis_depletion_age, _, crisis_shortfall_present = _simulate_trajectory(
            current_age=current_age,
            retire_age=retire_age,
            life_expectancy=life_expectancy,
            current_assets=current_assets,
            monthly_saving=monthly_saving,
            norm_weights=norm_weights,
            asset_cagrs=asset_cagrs,
            target_monthly_living=target_monthly_living,
            monthly_pension_present=monthly_pension_present,
            inflation_rate=inflation_rate,
            stock_crisis_mdd_rate=stock_mdd_rate,
            post_retire_cagr=post_retire_cagr,
        )
        crisis_final_entry = crisis_timeline[-1]

        # 은퇴 직후 주식 잔액에만 -54.54% 적용했을 때의 실제 손실액
        dep_before = at_retire_asset_balances_present.get("deposit", 0)
        bond_before = at_retire_asset_balances_present.get("bond", 0)
        stock_at_retire_present = at_retire_asset_balances_present.get("stock", 0)
        retire_loss_present = round(stock_at_retire_present * abs(stock_mdd_rate))
        stock_after = max(0, stock_at_retire_present - retire_loss_present)
        total_after_present = dep_before + bond_before + stock_after
        total_change_present = total_after_present - retire_total_present
        total_change_pct = round((total_change_present / retire_total_present) * 100.0, 1) if retire_total_present > 0 else 0.0

        retire_loss_nominal = round(
            retire_entry["balance_nominal"]
            * (stock_at_retire_present / retire_total_present if retire_total_present > 0 else 0.0)
            * abs(stock_mdd_rate)
        )
        effective_shock_pct = round((retire_loss_present / retire_total_present) * 100, 2) if retire_total_present > 0 else 0.0

        if depletion_age is None and crisis_depletion_age is None:
            depletion_diff_years = 0
        elif depletion_age is None and crisis_depletion_age is not None:
            depletion_diff_years = life_expectancy - crisis_depletion_age
        elif depletion_age is not None and crisis_depletion_age is None:
            depletion_diff_years = 0
        else:
            depletion_diff_years = depletion_age - crisis_depletion_age

        asset_comparison_rows = [
            {
                "key": "deposit",
                "label": "예금",
                "before_present": dep_before,
                "after_present": dep_before,
                "change_present": 0,
                "change_text": "0원",
            },
            {
                "key": "bond",
                "label": "채권",
                "before_present": bond_before,
                "after_present": bond_before,
                "change_present": 0,
                "change_text": "0원 (낙폭 계산 불가)",
            },
            {
                "key": "stock",
                "label": "주식",
                "before_present": stock_at_retire_present,
                "after_present": stock_after,
                "change_present": stock_after - stock_at_retire_present,
                "change_text": f"−{retire_loss_present:,}원" if retire_loss_present > 0 else "0원",
            },
            {
                "key": "total",
                "label": "합계",
                "before_present": retire_total_present,
                "after_present": total_after_present,
                "change_present": total_change_present,
                "change_pct": total_change_pct,
                "change_text": (
                    f"−{abs(total_change_present):,}원 (−{abs(total_change_pct):.1f}%)"
                    if total_change_present < 0
                    else "0원 (0.0%)"
                ),
            },
        ]

        asset_label_map = {"deposit": "예금", "bond": "채권", "stock": "주식"}
        weight_change_items = []
        for k in asset_keys:
            init_w = initial_weights_pct[k]
            ret_w = at_retire_weights_pct[k]
            diff_p = round(ret_w - init_w, 1)
            weight_change_items.append(
                {
                    "key": k,
                    "label": asset_label_map[k],
                    "initial_pct": init_w,
                    "retire_pct": ret_w,
                    "diff_pct_p": diff_p,
                    "direction": "up" if diff_p > 0 else ("down" if diff_p < 0 else "flat"),
                }
            )
        stock_increased = at_retire_weights_pct.get("stock", 0.0) > initial_weights_pct.get("stock", 0.0)

        # 매년 리밸런싱한 경우 (100−나이 법칙) 비교 시뮬레이션
        _, _, _, _, reb_retire_present, _ = _simulate_rebalanced_trajectory(
            current_age=current_age,
            retire_age=retire_age,
            life_expectancy=life_expectancy,
            current_assets=current_assets,
            monthly_saving=monthly_saving,
            norm_weights=norm_weights,
            asset_cagrs=asset_cagrs,
            target_monthly_living=target_monthly_living,
            monthly_pension_present=monthly_pension_present,
            inflation_rate=inflation_rate,
            stock_crisis_mdd_rate=0.0,
            post_retire_cagr=post_retire_cagr,
        )
        reb_crisis_tl, reb_crisis_dep, _, reb_crisis_shortfall, _, reb_stock_at_retire = _simulate_rebalanced_trajectory(
            current_age=current_age,
            retire_age=retire_age,
            life_expectancy=life_expectancy,
            current_assets=current_assets,
            monthly_saving=monthly_saving,
            norm_weights=norm_weights,
            asset_cagrs=asset_cagrs,
            target_monthly_living=target_monthly_living,
            monthly_pension_present=monthly_pension_present,
            inflation_rate=inflation_rate,
            stock_crisis_mdd_rate=stock_mdd_rate,
            post_retire_cagr=post_retire_cagr,
        )
        reb_retire_w = _rebalance_weights_for_age(retire_age, norm_weights)
        reb_retire_weights_pct = {}
        acc_rw = 0.0
        for idx, k in enumerate(asset_keys):
            if idx < len(asset_keys) - 1:
                rw = round(reb_retire_w[k] * 100.0, 1)
                reb_retire_weights_pct[k] = rw
                acc_rw += rw
            else:
                reb_retire_weights_pct[k] = round(max(0.0, 100.0 - acc_rw), 1)

        reb_weight_items = []
        for k in asset_keys:
            init_w = initial_weights_pct[k]
            ret_w = reb_retire_weights_pct[k]
            diff_p = round(ret_w - init_w, 1)
            reb_weight_items.append(
                {
                    "key": k,
                    "label": asset_label_map[k],
                    "initial_pct": init_w,
                    "retire_pct": ret_w,
                    "diff_pct_p": diff_p,
                    "direction": "up" if diff_p > 0 else ("down" if diff_p < 0 else "flat"),
                }
            )

        reb_loss_present = round(reb_stock_at_retire * abs(stock_mdd_rate))
        reb_after_crisis_present = max(0, reb_retire_present - reb_loss_present)
        reb_crisis_final_present = reb_crisis_tl[-1]["balance_present"]

        def _crisis_outcome_text(dep_age: int | None, fin_pres: int, short_pres: int) -> str:
            if dep_age is None:
                return f"잔액 {fin_pres:,}원"
            return f"{dep_age}세 소진 · {short_pres:,}원 부족"

        rebalance_data = {
            "rule": config.REBALANCE_RULE,
            "at_retire_weights_pct": reb_retire_weights_pct,
            "weight_changes": {
                "items": reb_weight_items,
                "note": "은퇴 직전 주식 비중을 낮춰서 폭락 때 피해가 줄어요",
            },
            "comparison_table": {
                "rows": [
                    {
                        "label": "은퇴 시 자산 합계 (위기 없음)",
                        "no_rebalance_text": f"{retire_total_present:,}원",
                        "rebalance_text": f"{reb_retire_present:,}원",
                        "no_rebalance_val": retire_total_present,
                        "rebalance_val": reb_retire_present,
                    },
                    {
                        "label": "위기 직후 자산 합계",
                        "no_rebalance_text": f"{total_after_present:,}원",
                        "rebalance_text": f"{reb_after_crisis_present:,}원",
                        "no_rebalance_val": total_after_present,
                        "rebalance_val": reb_after_crisis_present,
                    },
                    {
                        "label": "위기 손실액",
                        "no_rebalance_text": f"−{retire_loss_present:,}원" if retire_loss_present > 0 else "0원",
                        "rebalance_text": f"−{reb_loss_present:,}원" if reb_loss_present > 0 else "0원",
                        "no_rebalance_val": retire_loss_present,
                        "rebalance_val": reb_loss_present,
                    },
                    {
                        "label": f"{life_expectancy}세 잔액 또는 부족액 (위기 발생 시)",
                        "no_rebalance_text": _crisis_outcome_text(
                            crisis_depletion_age,
                            crisis_final_entry["balance_present"],
                            crisis_shortfall_present,
                        ),
                        "rebalance_text": _crisis_outcome_text(
                            reb_crisis_dep,
                            reb_crisis_final_present,
                            reb_crisis_shortfall,
                        ),
                        "no_rebalance_val": crisis_final_entry["balance_present"] if crisis_depletion_age is None else -crisis_shortfall_present,
                        "rebalance_val": reb_crisis_final_present if reb_crisis_dep is None else -reb_crisis_shortfall,
                    },
                ],
                "tradeoff_note": (
                    "위기가 없으면 수익은 조금 줄지만, 위기가 오면 손실이 줄어요"
                    if reb_retire_present < retire_total_present
                    else ""
                ),
            },
        }

        cautions.append(
            "위기 시나리오에서는 은퇴 직후 주식 잔액에만 2008년 최대 낙폭을 적용하고 예금·채권은 감소 없음으로 처리했습니다."
        )

        crisis_data = {
            "enabled": True,
            "shock_rate_pct": -effective_shock_pct,
            "stock_mdd_pct": stock_mdd_pct,
            "retire_loss_present": retire_loss_present,
            "retire_loss_nominal": retire_loss_nominal,
            "depletion_age_diff_years": depletion_diff_years,
            "asset_comparison": {
                "rows": asset_comparison_rows,
                "total_before_present": retire_total_present,
                "total_after_present": total_after_present,
            },
            "weight_changes": {
                "items": weight_change_items,
                "stock_increased": stock_increased,
                "stock_increase_note": "주식 비중이 커져서 폭락 때 피해도 커져요" if stock_increased else "",
            },
            "rebalance": rebalance_data,
            "normal": {
                "depletion_age": depletion_age,
                "final_balance_present": final_entry["balance_present"],
                "shortfall_present": normal_shortfall_present,
                "sufficiency": _build_sufficiency(
                    depletion_age,
                    final_entry["balance_present"],
                    normal_shortfall_present,
                    check_tight=False,
                ),
                "timeline": timeline,
            },
            "crisis": {
                "depletion_age": crisis_depletion_age,
                "final_balance_present": crisis_final_entry["balance_present"],
                "final_balance_nominal": crisis_final_entry["balance_nominal"],
                "shortfall_present": crisis_shortfall_present,
                "sufficiency": _build_sufficiency(
                    crisis_depletion_age,
                    crisis_final_entry["balance_present"],
                    crisis_shortfall_present,
                    check_tight=True,
                ),
                "timeline": crisis_timeline,
            },
        }

    # 노후 자금 방정식 4칸 (모두 오늘 가치 기준)
    pension_years = max(0, life_expectancy - config.PENSION_START_AGE)
    pension_total_present = round(float(monthly_pension_present) * 12 * pension_years)
    retire_years = max(0, life_expectancy - retire_age)
    needed_total_present = round(float(target_monthly_living) * 12 * retire_years)

    is_surplus = depletion_age is None
    surplus_present = final_entry["balance_present"] if is_surplus else 0
    shortfall_present = 0 if is_surplus else normal_shortfall_present
    post_retire_gain_present = max(
        0,
        (surplus_present if is_surplus else -shortfall_present)
        + needed_total_present
        - retire_total_present
        - pension_total_present,
    )
    combined_total_present = pension_total_present + retire_total_present + post_retire_gain_present

    if is_surplus:
        eq_base = max(combined_total_present, 1)
        pension_bar_pct = round((pension_total_present / eq_base) * 100, 1)
        assets_bar_pct = round((retire_total_present / eq_base) * 100, 1)
        post_retire_gain_bar_pct = round(max(0.0, 100.0 - pension_bar_pct - assets_bar_pct), 1)
        needed_line_pct = round(min(100.0, (needed_total_present / eq_base) * 100), 1)
        shortfall_bar_pct = 0.0
        surplus_bar_pct = round(max(0.0, 100.0 - needed_line_pct), 1)
    else:
        eq_base = max(needed_total_present, 1)
        pension_bar_pct = round((pension_total_present / eq_base) * 100, 1)
        assets_bar_pct = round((retire_total_present / eq_base) * 100, 1)
        post_retire_gain_bar_pct = round((post_retire_gain_present / eq_base) * 100, 1)
        shortfall_bar_pct = round(
            max(0.0, 100.0 - pension_bar_pct - assets_bar_pct - post_retire_gain_bar_pct),
            1,
        )
        needed_line_pct = 100.0
        surplus_bar_pct = 0.0

    retirement_equation = {
        "pension_start_age": config.PENSION_START_AGE,
        "life_expectancy": life_expectancy,
        "pension_years": pension_years,
        "retire_years": retire_years,
        "pension_total_present": pension_total_present,
        "assets_total_present": retire_total_present,
        "post_retire_gain_present": post_retire_gain_present,
        "combined_total_present": combined_total_present,
        "needed_total_present": needed_total_present,
        "is_surplus": is_surplus,
        "shortfall_present": shortfall_present,
        "surplus_present": surplus_present,
        "pension_bar_pct": pension_bar_pct,
        "assets_bar_pct": assets_bar_pct,
        "post_retire_gain_bar_pct": post_retire_gain_bar_pct,
        "shortfall_bar_pct": shortfall_bar_pct,
        "surplus_bar_pct": surplus_bar_pct,
        "needed_line_pct": needed_line_pct,
    }

    result = {
        "current_age": current_age,
        "retire_age": retire_age,
        "life_expectancy": life_expectancy,
        "pension_start_age": config.PENSION_START_AGE,
        "portfolio_return_pct": round(portfolio_annual_return * 100, 2),
        "post_retire_return_pct": round(post_retire_cagr * 100, 2),
        "weights_pct": initial_weights_pct,
        "at_retire_weights_pct": at_retire_weights_pct,
        "has_temp_returns": asset_returns_data.get("has_temp", False),
        "depletion_age": depletion_age,
        "shortfall_present": shortfall_present,
        "gap_years": gap_years,
        "gap_period_spending_present": gap_period_spending_present,
        "at_retire_balance_nominal": retire_entry["balance_nominal"],
        "at_retire_balance_present": retire_total_present,
        "at_retire_asset_balances_present": at_retire_asset_balances_present,
        "asset_principals_present": asset_principals_present,
        "retirement_equation": retirement_equation,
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


def _linear_glide_weights_for_age(
    age: int,
    current_age: int,
    retire_age: int,
    user_weights: dict[str, float],
    target_stock_ratio: float,
) -> dict[str, float]:
    """현재 나이에서 은퇴 나이까지 주식 비중을 매년 선형으로 조정한 목표 비중을 반환한다."""
    start_stock = user_weights.get("stock", 0.0)
    if retire_age <= current_age or age >= retire_age:
        target_stock = target_stock_ratio
    elif age <= current_age:
        target_stock = start_stock
    else:
        progress = (age - current_age) / float(retire_age - current_age)
        target_stock = start_stock + (target_stock_ratio - start_stock) * progress

    target_stock = max(0.0, min(1.0, target_stock))
    rem = max(0.0, 1.0 - target_stock)
    dep_w = user_weights.get("deposit", 0.0)
    bond_w = user_weights.get("bond", 0.0)
    dep_bond_sum = dep_w + bond_w
    if dep_bond_sum > 0:
        target_dep = rem * (dep_w / dep_bond_sum)
        target_bond = rem * (bond_w / dep_bond_sum)
    else:
        target_dep = rem * 0.5
        target_bond = rem * 0.5
    return {"deposit": target_dep, "bond": target_bond, "stock": target_stock}


def _simulate_glide_trajectory(
    current_age: int,
    retire_age: int,
    life_expectancy: int,
    current_assets: float,
    monthly_saving: float,
    norm_weights: dict[str, float],
    asset_cagrs: dict[str, float],
    target_monthly_living: float,
    monthly_pension_present: float,
    inflation_rate: float,
    glide: str = "none",
    target_stock_at_retire: float | None = None,
    stock_crisis_mdd_rate: float = 0.0,
    crisis_age: int | None = None,
    post_retire_cagr: float | None = None,
) -> dict:
    """glide('none' | '100_minus_age' | 'target_at_retire') 및 crisis_age를 지원하는 챗봇 시뮬레이션."""
    asset_keys = list(norm_weights.keys())
    monthly_returns = {k: (1.0 + asset_cagrs[k]) ** (1.0 / 12.0) - 1.0 for k in asset_keys}
    post_retire_monthly_return = (
        (1.0 + post_retire_cagr) ** (1.0 / 12.0) - 1.0
        if post_retire_cagr is not None
        else None
    )
    total_years = max(0, life_expectancy - current_age)
    retire_month = max(1, (retire_age - current_age) * 12 + 1)
    shock_age = retire_age if crisis_age is None else crisis_age
    shock_month = max(1, (shock_age - current_age) * 12 + 1)
    target_stock_ratio = (
        max(0.0, min(1.0, float(target_stock_at_retire) / 100.0))
        if target_stock_at_retire is not None
        else norm_weights.get("stock", 0.0)
    )

    def _weights_for_age(age_y: int) -> dict[str, float]:
        if glide == "100_minus_age":
            return _rebalance_weights_for_age(age_y, norm_weights)
        if glide == "target_at_retire":
            return _linear_glide_weights_for_age(age_y, current_age, retire_age, norm_weights, target_stock_ratio)
        return norm_weights

    init_w = _weights_for_age(current_age)
    balances_nominal = {k: float(current_assets) * init_w[k] for k in asset_keys}
    total_nominal = sum(balances_nominal.values())
    depletion_age = None
    depleted = False
    shortfall_present_acc = 0.0
    retire_total_present = round(total_nominal)
    retire_balances_present = {k: round(balances_nominal[k]) for k in asset_keys}
    crisis_loss_present = 0

    def _p_val(nom: float, inf_f: float) -> int:
        return round(nom / inf_f) if inf_f > 0 else round(nom)

    year_weights = init_w
    for m in range(1, total_years * 12 + 1):
        age_float = current_age + (m - 1) / 12.0
        age_int = int(age_float)
        inflation_factor = (1.0 + inflation_rate) ** (m / 12.0)
        prev_inf_factor = (1.0 + inflation_rate) ** ((m - 1) / 12.0)

        if not depleted:
            if glide in ("100_minus_age", "target_at_retire") and m % 12 == 1:
                year_weights = _weights_for_age(age_int)
                tot_b = sum(balances_nominal.values())
                for k in asset_keys:
                    balances_nominal[k] = tot_b * year_weights[k]

            if m == retire_month:
                tot_ret_nom = sum(balances_nominal.values())
                retire_total_present = max(0, _p_val(tot_ret_nom, prev_inf_factor))
                retire_balances_present = {
                    k: max(0, _p_val(balances_nominal[k], prev_inf_factor))
                    for k in asset_keys
                }

            if stock_crisis_mdd_rate < 0 and m == shock_month:
                stock_before_p = max(0, _p_val(balances_nominal.get("stock", 0.0), prev_inf_factor))
                crisis_loss_present = round(stock_before_p * abs(stock_crisis_mdd_rate))
                if "stock" in balances_nominal:
                    balances_nominal["stock"] *= max(0.0, 1.0 + stock_crisis_mdd_rate)

            if age_int < retire_age or post_retire_monthly_return is None:
                for k in asset_keys:
                    balances_nominal[k] *= 1.0 + monthly_returns[k]
            else:
                for k in asset_keys:
                    balances_nominal[k] *= 1.0 + post_retire_monthly_return

            if age_int < retire_age:
                saving_now = monthly_saving * inflation_factor
                add_w = year_weights if glide in ("100_minus_age", "target_at_retire") else norm_weights
                for k in asset_keys:
                    balances_nominal[k] += saving_now * add_w[k]
            else:
                pension_now = (
                    monthly_pension_present * inflation_factor
                    if age_int >= config.PENSION_START_AGE
                    else 0.0
                )
                living_now = target_monthly_living * inflation_factor
                net_withdrawal = max(0.0, living_now - pension_now)
                total_before = sum(balances_nominal.values())
                if net_withdrawal > 0:
                    if total_before <= 0:
                        shortfall_present_acc += net_withdrawal / inflation_factor
                    elif net_withdrawal >= total_before:
                        shortfall_present_acc += (net_withdrawal - total_before) / inflation_factor
                        for k in asset_keys:
                            balances_nominal[k] = 0.0
                    else:
                        for k in asset_keys:
                            share = balances_nominal[k] / total_before
                            balances_nominal[k] = max(0.0, balances_nominal[k] - net_withdrawal * share)

            total_nominal = sum(balances_nominal.values())
            if age_int >= retire_age and total_nominal <= 0:
                total_nominal = 0.0
                depleted = True
                if depletion_age is None:
                    depletion_age = int(current_age + m / 12.0)
        elif age_int >= retire_age:
            pension_pres = monthly_pension_present if age_int >= config.PENSION_START_AGE else 0.0
            shortfall_present_acc += max(0.0, target_monthly_living - pension_pres)

    final_inf = (1.0 + inflation_rate) ** total_years
    final_balance_present = max(0, _p_val(total_nominal, final_inf))

    at_retire_weights_pct = {}
    if retire_total_present > 0:
        acc_w = 0.0
        for idx, k in enumerate(asset_keys):
            if idx < len(asset_keys) - 1:
                w = round((retire_balances_present[k] / retire_total_present) * 100.0, 1)
                at_retire_weights_pct[k] = w
                acc_w += w
            else:
                at_retire_weights_pct[k] = round(max(0.0, 100.0 - acc_w), 1)
    else:
        rw = _weights_for_age(retire_age)
        at_retire_weights_pct = {k: round(rw[k] * 100.0, 1) for k in asset_keys}

    return {
        "at_retire_balance_present": retire_total_present,
        "at_retire_weights_pct": at_retire_weights_pct,
        "depletion_age": depletion_age,
        "final_balance_present": final_balance_present,
        "shortfall_present": round(shortfall_present_acc),
        "crisis_loss_present": crisis_loss_present,
    }


def run_chat_scenario(
    current_age: int,
    retire_age: int,
    current_assets: float,
    monthly_saving: float,
    weights: dict[str, float],
    target_monthly_living: float,
    monthly_pension_present: float,
    inflation_rate: float = config.DEFAULT_INFLATION_RATE,
    glide: str = "none",
    target_stock_at_retire: float | None = None,
    crisis: bool = True,
    crisis_age: int | None = None,
    data_dir: str = "data",
) -> dict:
    """챗봇 run_scenario 도구용 통합 시뮬레이션 결과를 반환한다."""
    life_expectancy = config.DEFAULT_LIFE_EXPECTANCY
    asset_returns_data = returns_calc.get_asset_returns(data_dir=data_dir)
    asset_cagrs = {k: asset_returns_data["assets"][k]["cagr"] for k in ("deposit", "bond", "stock")}
    post_retire_cagr = asset_cagrs[config.POST_RETIRE_RETURN]

    total_w = sum(float(weights.get(k, 0.0)) for k in ("deposit", "bond", "stock"))
    if total_w <= 0:
        norm_weights = {"deposit": 0.4, "bond": 0.2, "stock": 0.4}
    else:
        norm_weights = {k: float(weights.get(k, 0.0)) / total_w for k in ("deposit", "bond", "stock")}

    effective_crisis_age = retire_age if crisis_age is None else crisis_age

    # 기본값('none' + 은퇴 직후 위기)은 기존 plan_lifecycle 결과를 그대로 활용
    if glide == "none" and (not crisis or effective_crisis_age == retire_age):
        base = plan_lifecycle(
            current_age=current_age,
            retire_age=retire_age,
            life_expectancy=life_expectancy,
            current_assets=current_assets,
            monthly_saving=monthly_saving,
            weights=weights,
            target_monthly_living=target_monthly_living,
            monthly_pension_present=monthly_pension_present,
            inflation_rate=inflation_rate,
            crisis=crisis,
        )
        cc = base.get("crisis_comparison") or {}
        crisis_info = cc.get("crisis") or {}
        return {
            "at_retire_balance_present": base["at_retire_balance_present"],
            "retirement_equation": base["retirement_equation"],
            "depletion_age": base["depletion_age"],
            "final_balance_present": base["final_balance_present"],
            "shortfall_present": base["shortfall_present"],
            "required_monthly_saving": base["required_monthly_saving"],
            "at_retire_weights_pct": base["at_retire_weights_pct"],
            "crisis_enabled": bool(crisis),
            "crisis_age": effective_crisis_age if crisis else None,
            "crisis_loss_present": cc.get("retire_loss_present", 0) if crisis else 0,
            "crisis_depletion_age": crisis_info.get("depletion_age") if crisis else None,
            "crisis_final_balance_present": crisis_info.get("final_balance_present", 0) if crisis else None,
            "crisis_shortfall_present": crisis_info.get("shortfall_present", 0) if crisis else 0,
        }

    # 글라이드 패스 또는 특정 위기 나이 시뮬레이션
    normal = _simulate_glide_trajectory(
        current_age=current_age,
        retire_age=retire_age,
        life_expectancy=life_expectancy,
        current_assets=current_assets,
        monthly_saving=monthly_saving,
        norm_weights=norm_weights,
        asset_cagrs=asset_cagrs,
        target_monthly_living=target_monthly_living,
        monthly_pension_present=monthly_pension_present,
        inflation_rate=inflation_rate,
        glide=glide,
        target_stock_at_retire=target_stock_at_retire,
        stock_crisis_mdd_rate=0.0,
        crisis_age=None,
        post_retire_cagr=post_retire_cagr,
    )

    # 필요 월 저축 이분 탐색
    if current_age >= retire_age:
        req_saving = 0
    else:
        zero_res = _simulate_glide_trajectory(
            current_age, retire_age, life_expectancy, current_assets, 0.0,
            norm_weights, asset_cagrs, target_monthly_living, monthly_pension_present, inflation_rate,
            glide=glide, target_stock_at_retire=target_stock_at_retire, post_retire_cagr=post_retire_cagr,
        )
        if zero_res["depletion_age"] is None:
            req_saving = 0
        else:
            low, high = 0.0, 20_000_000.0
            for _ in range(40):
                mid = (low + high) / 2.0
                mid_res = _simulate_glide_trajectory(
                    current_age, retire_age, life_expectancy, current_assets, mid,
                    norm_weights, asset_cagrs, target_monthly_living, monthly_pension_present, inflation_rate,
                    glide=glide, target_stock_at_retire=target_stock_at_retire, post_retire_cagr=post_retire_cagr,
                )
                if mid_res["depletion_age"] is None:
                    high = mid
                else:
                    low = mid
            req_saving = round(high / 1000.0) * 1000

    pension_years = max(0, life_expectancy - config.PENSION_START_AGE)
    pension_total_present = round(float(monthly_pension_present) * 12 * pension_years)
    retire_years = max(0, life_expectancy - retire_age)
    needed_total_present = round(float(target_monthly_living) * 12 * retire_years)
    is_surplus = normal["depletion_age"] is None
    surplus_present = normal["final_balance_present"] if is_surplus else 0
    shortfall_present = 0 if is_surplus else normal["shortfall_present"]
    post_retire_gain_present = max(
        0,
        (surplus_present if is_surplus else -shortfall_present)
        + needed_total_present
        - normal["at_retire_balance_present"]
        - pension_total_present,
    )

    crisis_res = None
    if crisis:
        mdd_info = asset_returns_data.get("mdd") or returns_calc.get_asset_mdd(data_dir=data_dir)
        stock_mdd_pct = mdd_info.get("stock", {}).get("mdd_pct") or 0.0
        stock_mdd_rate = stock_mdd_pct / 100.0
        crisis_res = _simulate_glide_trajectory(
            current_age=current_age,
            retire_age=retire_age,
            life_expectancy=life_expectancy,
            current_assets=current_assets,
            monthly_saving=monthly_saving,
            norm_weights=norm_weights,
            asset_cagrs=asset_cagrs,
            target_monthly_living=target_monthly_living,
            monthly_pension_present=monthly_pension_present,
            inflation_rate=inflation_rate,
            glide=glide,
            target_stock_at_retire=target_stock_at_retire,
            stock_crisis_mdd_rate=stock_mdd_rate,
            crisis_age=effective_crisis_age,
            post_retire_cagr=post_retire_cagr,
        )

    return {
        "at_retire_balance_present": normal["at_retire_balance_present"],
        "retirement_equation": {
            "pension_total_present": pension_total_present,
            "assets_total_present": normal["at_retire_balance_present"],
            "post_retire_gain_present": post_retire_gain_present,
            "needed_total_present": needed_total_present,
            "is_surplus": is_surplus,
            "surplus_present": surplus_present,
            "shortfall_present": shortfall_present,
        },
        "depletion_age": normal["depletion_age"],
        "final_balance_present": normal["final_balance_present"],
        "shortfall_present": shortfall_present,
        "required_monthly_saving": req_saving,
        "at_retire_weights_pct": normal["at_retire_weights_pct"],
        "crisis_enabled": bool(crisis),
        "crisis_age": effective_crisis_age if crisis else None,
        "crisis_loss_present": crisis_res["crisis_loss_present"] if crisis_res else 0,
        "crisis_depletion_age": crisis_res["depletion_age"] if crisis_res else None,
        "crisis_final_balance_present": crisis_res["final_balance_present"] if crisis_res else None,
        "crisis_shortfall_present": crisis_res["shortfall_present"] if crisis_res else 0,
    }
