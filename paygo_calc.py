"""
제5차 국민연금 재정계산 부과방식비용률(data/paygo_cost_rate.csv) 기반
직장가입자 본인 월 부담액 계산 모듈.
- 비어 있는 연도는 보간하지 않고, 가장 가까운 표 연도 값을 그대로 사용한다.
"""

import logging
import os

import pandas as pd

import config

logger = logging.getLogger(__name__)

_PAYGO_CACHE: list[dict] | None = None
CHART_PROJECTION_YEARS = (2030, 2040, 2050, 2060, 2070, 2080)


def _load_paygo_rows(data_dir: str = "data") -> list[dict]:
    """data/paygo_cost_rate.csv를 로드해 연도별 레코드 목록으로 반환한다."""
    global _PAYGO_CACHE
    if _PAYGO_CACHE is not None and data_dir == "data":
        return _PAYGO_CACHE

    path = os.path.join(data_dir, "paygo_cost_rate.csv")
    if not os.path.exists(path):
        raise FileNotFoundError(f"{path} 파일이 존재하지 않습니다.")

    df = pd.read_csv(path, encoding="utf-8-sig")
    rows = []
    for _, r in df.iterrows():
        year = int(r["연도"])
        paygo_rate_pct = float(r["부과방식비용률(%)"])
        sys_dep_pct = float(r["제도부양비(%)"])
        emp_rate_pct = round(paygo_rate_pct * config.EMPLOYEE_CONTRIBUTION_SHARE, 4)
        emp_monthly_won = round(config.A_VALUE_2026 * (emp_rate_pct / 100.0))
        emp_monthly_man = round(emp_monthly_won / 10000.0, 1)

        rows.append(
            {
                "year": year,
                "data_type": "추계",
                "paygo_rate_pct": paygo_rate_pct,
                "employee_rate_pct": emp_rate_pct,
                "system_dependency_pct": sys_dep_pct,
                "employee_monthly_won": emp_monthly_won,
                "employee_monthly_man_won": emp_monthly_man,
            }
        )

    rows.sort(key=lambda x: x["year"])
    logger.info("[DATA] paygo_cost_rate.csv 로드 완료 | %d행 (%d~%d년)", len(rows), rows[0]["year"], rows[-1]["year"])
    if data_dir == "data":
        _PAYGO_CACHE = rows
    return rows


def calculate_paygo(birth_year: int | None = None, data_dir: str = "data") -> dict:
    """
    2026년 실제 보험료율 기준 본인 월 부담액과 부과방식비용률 추계치(2030~2080+)를 비교해 반환한다.
    """
    rows = _load_paygo_rows(data_dir)

    # 2026년 실제 보험료율 (9.5% -> 직장가입자 본인 4.75% -> 151,692원)
    rate_2026_pct = round(config.get_contribution_rate(2026) * 100.0, 2)
    emp_rate_2026_pct = round(rate_2026_pct * config.EMPLOYEE_CONTRIBUTION_SHARE, 4)
    monthly_2026_won = round(config.A_VALUE_2026 * (emp_rate_2026_pct / 100.0))
    monthly_2026_man = round(monthly_2026_won / 10000.0, 1)

    now_2026 = {
        "year": 2026,
        "data_type": "실제",
        "paygo_rate_pct": rate_2026_pct,
        "employee_rate_pct": emp_rate_2026_pct,
        "employee_monthly_won": monthly_2026_won,
        "employee_monthly_man_won": monthly_2026_man,
    }

    # 막대 그래프용 시계열: 2026 실제 + 2030·2040·2050·2060·2070·2080 추계
    chart_series = [now_2026] + [r for r in rows if r["year"] in CHART_PROJECTION_YEARS]

    # 내 65세 도달 연도 매칭 (보간 없이 가장 가까운 표 연도 사용)
    my_65 = None
    if birth_year is not None:
        target_year = int(birth_year) + config.PENSION_START_AGE
        nearest = min(rows, key=lambda r: (abs(r["year"] - target_year), r["year"]))
        is_exact = nearest["year"] == target_year
        ratio_to_2026 = round(nearest["employee_monthly_won"] / monthly_2026_won, 1) if monthly_2026_won > 0 else 0.0
        my_65 = {
            "target_year": target_year,
            "matched_year": nearest["year"],
            "is_exact_year": is_exact,
            "basis_label": f"{nearest['year']}년 기준" if not is_exact else f"{nearest['year']}년",
            "paygo_rate_pct": nearest["paygo_rate_pct"],
            "employee_rate_pct": nearest["employee_rate_pct"],
            "employee_monthly_won": nearest["employee_monthly_won"],
            "employee_monthly_man_won": nearest["employee_monthly_man_won"],
            "ratio_to_2026": ratio_to_2026,
        }

    logger.info(
        "[CALC] 부과방식비용률 계산 완료: 2026=%d원, my_65=%s",
        monthly_2026_won,
        my_65["matched_year"] if my_65 else None,
    )

    return {
        "a_value_2026": config.A_VALUE_2026,
        "now_2026": now_2026,
        "my_65": my_65,
        "chart_series": chart_series,
        "all_rows": rows,
    }
