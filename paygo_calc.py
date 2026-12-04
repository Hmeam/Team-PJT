"""
보건복지부 「연금개혁 Q&A」(13·43 개혁후) 기준 기금 소진 전후 보험료율 및
직장가입자 본인 월 부담액 계산 모듈.
- 기금 소진 전(2026~2070): config.py 법정 보험료율 ÷ 2 × A값(3,193,511원)
- 기금 소진 후(2079, 2093): data/pension_reform_projection.csv 필요 보험료율 ÷ 2 × A값 (보간 금지)
"""

import logging
import os

import pandas as pd

import config

logger = logging.getLogger(__name__)

_REFORM_CACHE: dict | None = None
_REFORM_SCENARIO_CACHE: dict[str, dict] = {}
STATUTORY_BAR_YEARS = (2026, 2030, 2040, 2050, 2060, 2070)


def _load_reform_projection(data_dir: str = config.DATA_DIR) -> dict:
    """data/pension_reform_projection.csv에서 '13·43(개혁후)' 행을 로드한다."""
    global _REFORM_CACHE
    if _REFORM_CACHE is not None and data_dir == config.DATA_DIR:
        return _REFORM_CACHE

    path = os.path.join(data_dir, "pension_reform_projection.csv")
    if not os.path.exists(path):
        raise FileNotFoundError(f"{path} 파일이 존재하지 않습니다.")

    df = pd.read_csv(path, encoding="utf-8-sig")
    target = df[df["구분"].astype(str).str.strip() == "13·43(개혁후)"]
    if target.empty:
        raise ValueError("'13·43(개혁후)' 행을 찾을 수 없습니다.")

    row = target.iloc[0]
    info = {
        "label": str(row["구분"]).strip(),
        "statutory_rate_pct": float(row["보험료율(%)"]),
        "replacement_rate_pct": float(row["소득대체율(%)"]),
        "depletion_year": int(row["기금소진연도"]),
        "peak_year": int(row["최고연도"]),
        "peak_rate_pct": float(row["필요보험료율_최고(%)"]),
        "rate_2093_pct": float(row["필요보험료율_2093(%)"]),
        "balanced_rate_pct": float(row["수지균형보험료율(%)"]),
        "fund_return_assumption_pct": float(row["기금투자수익률가정(%)"]),
    }

    logger.info(
        "[DATA] pension_reform_projection.csv 로드 완료 | 소진=%d년, 최고=%d년(%.1f%%), 2093년=%.1f%%",
        info["depletion_year"],
        info["peak_year"],
        info["peak_rate_pct"],
        info["rate_2093_pct"],
    )
    if data_dir == config.DATA_DIR:
        _REFORM_CACHE = info
    return info


def _build_entry(year: int, total_rate_pct: float, phase: str, base_income: int) -> dict:
    """총 보험료율(%)로부터 직장인 본인 부담률과 월 부담액을 계산한다."""
    emp_rate_pct = round(total_rate_pct * config.EMPLOYEE_CONTRIBUTION_SHARE, 4)
    emp_monthly_won = round(base_income * (emp_rate_pct / 100.0))
    emp_monthly_man = round(emp_monthly_won / 10000.0, 1)
    return {
        "year": year,
        "phase": phase,  # "소진 전" 또는 "소진 후"
        "total_rate_pct": round(total_rate_pct, 2),
        "employee_rate_pct": emp_rate_pct,
        "employee_monthly_won": emp_monthly_won,
        "employee_monthly_man_won": emp_monthly_man,
    }


def calculate_paygo(
    birth_year: int | None = None,
    monthly_salary: float | None = None,
    data_dir: str = config.DATA_DIR,
) -> dict:
    """
    기금 소진 전(법정 보험료율)과 소진 후(필요 보험료율)의 직장인 본인 월 부담액을 계산한다.
    월급은 기준소득월액 상·하한(410,000~6,590,000원)으로 잘라서 계산한다.
    """
    reform = _load_reform_projection(data_dir)
    depletion_year = reform["depletion_year"]  # 2071

    input_salary = round(float(monthly_salary)) if monthly_salary is not None else config.A_VALUE_2026
    if input_salary <= 0:
        raise ValueError("월급은 0원보다 커야 합니다.")

    base_income = int(max(config.INCOME_FLOOR, min(config.INCOME_CEILING, input_salary)))
    clamped_type = None
    clamped_note = None
    if input_salary > config.INCOME_CEILING:
        clamped_type = "ceiling"
        clamped_note = f"상한({config.INCOME_CEILING // 10000:,}만 원) 기준으로 계산했어요"
    elif input_salary < config.INCOME_FLOOR:
        clamped_type = "floor"
        clamped_note = f"하한({config.INCOME_FLOOR // 10000:,}만 원) 기준으로 계산했어요"

    is_default_salary = input_salary == config.A_VALUE_2026

    # 소진 전 막대 (2026, 2030, 2040, 2050, 2060, 2070)
    pre_entries = [
        _build_entry(y, config.get_contribution_rate(y) * 100.0, "소진 전", base_income)
        for y in STATUTORY_BAR_YEARS
    ]

    # 소진 후 막대 (2079, 2093 — 보간 금지)
    post_entries = [
        _build_entry(reform["peak_year"], reform["peak_rate_pct"], "소진 후", base_income),
        _build_entry(2093, reform["rate_2093_pct"], "소진 후", base_income),
    ]

    chart_series = pre_entries + post_entries

    entry_2026 = pre_entries[0]
    entry_2070 = pre_entries[-1]
    entry_peak = post_entries[0]
    peak_ratio = round(entry_peak["employee_monthly_won"] / entry_2070["employee_monthly_won"], 1)

    # 내 65세 도달 연도 매칭
    my_65 = None
    if birth_year is not None:
        target_year = int(birth_year) + config.PENSION_START_AGE
        if target_year < depletion_year:
            # 2071년 이전이면 그해 법정 보험료
            stat_rate_pct = config.get_contribution_rate(target_year) * 100.0
            matched_entry = _build_entry(target_year, stat_rate_pct, "소진 전", base_income)
            # 그래프에서 가장 가까운 막대 연도(또는 일치 연도) 강조용
            nearest_bar = min(pre_entries, key=lambda r: (abs(r["year"] - target_year), r["year"]))
            my_65 = {
                "target_year": target_year,
                "matched_year": target_year,
                "highlight_bar_year": nearest_bar["year"] if target_year in STATUTORY_BAR_YEARS else None,
                "is_exact_year": True,
                "basis_label": f"{target_year}년 법정",
                "phase": "소진 전",
                "total_rate_pct": matched_entry["total_rate_pct"],
                "employee_rate_pct": matched_entry["employee_rate_pct"],
                "employee_monthly_won": matched_entry["employee_monthly_won"],
                "employee_monthly_man_won": matched_entry["employee_monthly_man_won"],
                "is_year_2070": target_year == 2070,
            }
        else:
            # 2071년 이후면 가장 가까운 소진 후 연도(2079 또는 2093) 사용 (보간 금지)
            nearest = min(post_entries, key=lambda r: (abs(r["year"] - target_year), r["year"]))
            is_exact = nearest["year"] == target_year
            my_65 = {
                "target_year": target_year,
                "matched_year": nearest["year"],
                "highlight_bar_year": nearest["year"],
                "is_exact_year": is_exact,
                "basis_label": f"{nearest['year']}년 기준",
                "phase": "소진 후",
                "total_rate_pct": nearest["total_rate_pct"],
                "employee_rate_pct": nearest["employee_rate_pct"],
                "employee_monthly_won": nearest["employee_monthly_won"],
                "employee_monthly_man_won": nearest["employee_monthly_man_won"],
                "is_year_2070": False,
            }

    logger.info(
        "[CALC] 기금 소진 전후 보험료 계산 완료: base_income=%d원, 2070=%d원 -> 소진(%d) 후 %d=%d원 (%.1f배)",
        base_income,
        entry_2070["employee_monthly_won"],
        depletion_year,
        entry_peak["year"],
        entry_peak["employee_monthly_won"],
        peak_ratio,
    )

    return {
        "a_value_2026": config.A_VALUE_2026,
        "input_salary": input_salary,
        "base_income": base_income,
        "is_default_salary": is_default_salary,
        "clamped_type": clamped_type,
        "clamped_note": clamped_note,
        "depletion_year": depletion_year,
        "fund_return_assumption_pct": reform["fund_return_assumption_pct"],
        "now_2026": entry_2026,
        "statutory_2070": entry_2070,
        "peak_after_depletion": entry_peak,
        "peak_ratio_to_2070": peak_ratio,
        "my_65": my_65,
        "chart_series": chart_series,
    }


def get_reform_projection(scenario: str = "13_43", data_dir: str = config.DATA_DIR) -> dict:
    """data/pension_reform_projection.csv에서 '13_43' 또는 '9_40' 대안 행을 그대로 반환한다."""
    scenario_norm = "9_40" if str(scenario).strip() == "9_40" else "13_43"
    if data_dir == config.DATA_DIR and scenario_norm in _REFORM_SCENARIO_CACHE:
        return _REFORM_SCENARIO_CACHE[scenario_norm]

    key = "9·40(개혁전)" if scenario_norm == "9_40" else "13·43(개혁후)"
    path = os.path.join(data_dir, "pension_reform_projection.csv")
    if not os.path.exists(path):
        raise FileNotFoundError(f"{path} 파일이 존재하지 않습니다.")

    df = pd.read_csv(path, encoding="utf-8-sig")
    target = df[df["구분"].astype(str).str.strip() == key]
    if target.empty:
        raise ValueError(f"'{key}' 행을 찾을 수 없습니다.")

    row = target.iloc[0]
    result = {
        "scenario": scenario_norm,
        "label": str(row["구분"]).strip(),
        "statutory_rate_pct": float(row["보험료율(%)"]),
        "replacement_rate_pct": float(row["소득대체율(%)"]),
        "depletion_year": int(row["기금소진연도"]),
        "peak_year": int(row["최고연도"]),
        "peak_rate_pct": float(row["필요보험료율_최고(%)"]),
        "rate_2093_pct": float(row["필요보험료율_2093(%)"]),
        "balanced_rate_pct": float(row["수지균형보험료율(%)"]),
        "fund_return_assumption_pct": float(row["기금투자수익률가정(%)"]),
        "source": str(row["출처"]).strip(),
    }
    if data_dir == config.DATA_DIR:
        _REFORM_SCENARIO_CACHE[scenario_norm] = result
    return result
