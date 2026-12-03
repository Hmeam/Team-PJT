"""
국민연금 납입액·예상 수령액 계산 모듈.
모든 계산 상수는 config.py에서 가져오며, 모든 금액 결과는 명목 금액과 오늘 가치(현재가치)를 함께 반환한다.
"""

import datetime
import logging

import config

logger = logging.getLogger(__name__)


def clamp_income(
    monthly_salary: float,
    floor: float = config.INCOME_FLOOR,
    ceiling: float = config.INCOME_CEILING,
) -> int:
    """월급을 기준소득월액 하한~상한 범위로 자른다."""
    return int(max(round(floor), min(round(ceiling), round(monthly_salary))))


def calculate_pension(
    birth_year: int,
    start_age: int,
    retire_age: int,
    monthly_salary: float,
    wage_growth_rate: float = 0.0,
    inflation_rate: float = 0.0,
    current_year: int | None = None,
) -> dict:
    """
    국민연금 납입액 및 예상 월 수령액을 계산한다.

    Args:
        birth_year: 출생연도 (예: 1998)
        start_age: 취업(가입 시작) 나이
        retire_age: 은퇴 나이 (의무가입 상한 60세 미만까지 가입)
        monthly_salary: 세전 월급 (원)
        wage_growth_rate: 연 임금상승률 (소수, 예: 0.034)
        inflation_rate: 연 물가상승률 (소수, 예: 0.020)
        current_year: 기준연도 (미지정 시 올해 연도)
    """
    if current_year is None:
        current_year = datetime.date.today().year

    join_end_age = min(retire_age, config.MANDATORY_JOIN_MAX_AGE)
    contribution_years = max(0, join_end_age - start_age)
    contribution_months = contribution_years * 12

    base_income = clamp_income(monthly_salary)
    start_year = birth_year + start_age
    pension_start_year = birth_year + config.PENSION_START_AGE

    # 연도별 보험료 및 비례상수 기록 (기준소득월액 × 해당 연도 보험료율)
    # 임금상승률 반영 시 각 연도 기준소득월액을 (year - current_year)만큼 조정하고,
    # 오늘 가치 납입액은 물가상승률로 (year - current_year)만큼 할인한다.
    yearly_contributions = []
    total_contribution_nominal = 0.0
    total_contribution_present = 0.0
    employee_contribution_nominal = 0.0
    employee_contribution_present = 0.0
    weighted_const_sum = 0.0

    for idx in range(contribution_years):
        year = start_year + idx
        year_diff = year - current_year
        rate = config.get_contribution_rate(year)
        prop_const = config.get_proportional_constant(year)

        wage_factor = (1.0 + wage_growth_rate) ** year_diff
        inflation_factor = (1.0 + inflation_rate) ** year_diff

        yearly_floor = config.INCOME_FLOOR * wage_factor
        yearly_ceiling = config.INCOME_CEILING * wage_factor
        yearly_base_income = clamp_income(
            monthly_salary * wage_factor,
            floor=yearly_floor,
            ceiling=yearly_ceiling,
        )
        annual_total_nominal = yearly_base_income * rate * 12
        annual_employee_nominal = annual_total_nominal * config.EMPLOYEE_CONTRIBUTION_SHARE

        annual_total_present = annual_total_nominal / inflation_factor
        annual_employee_present = annual_employee_nominal / inflation_factor

        total_contribution_nominal += annual_total_nominal
        total_contribution_present += annual_total_present
        employee_contribution_nominal += annual_employee_nominal
        employee_contribution_present += annual_employee_present
        weighted_const_sum += prop_const * 12

        yearly_contributions.append(
            {
                "year": year,
                "age": start_age + idx,
                "rate": rate,
                "proportional_const": prop_const,
                "annual_total": round(annual_total_nominal),
                "annual_employee": round(annual_employee_nominal),
                "annual_total_present": round(annual_total_present),
                "annual_employee_present": round(annual_employee_present),
            }
        )

    cautions = []
    if monthly_salary < config.INCOME_FLOOR:
        cautions.append(
            f"입력 월급({round(monthly_salary):,}원)이 기준소득월액 하한({config.INCOME_FLOOR:,}원) 미만이어서 하한액으로 계산했습니다."
        )
    elif monthly_salary > config.INCOME_CEILING:
        cautions.append(
            f"입력 월급({round(monthly_salary):,}원)이 기준소득월액 상한({config.INCOME_CEILING:,}원)을 초과해 상한액으로 계산했습니다."
        )

    # 최소 가입기간(120개월) 미만이면 연금 0원 및 반환일시금 대상 반환
    if contribution_months < config.MIN_CONTRIBUTION_MONTHS:
        cautions.append(
            f"가입기간이 {contribution_months}개월({contribution_years}년)로 최소 가입기간(120개월) 미만이라 반환일시금 대상입니다."
        )
        result = {
            "eligible": False,
            "status_message": "반환일시금 대상",
            "contribution_years": contribution_years,
            "contribution_months": contribution_months,
            "base_income": base_income,
            "pension_start_age": config.PENSION_START_AGE,
            "pension_start_year": pension_start_year,
            "monthly_pension_nominal": 0,
            "monthly_pension_present": 0,
            "annual_pension_nominal": 0,
            "annual_pension_present": 0,
            "total_contribution_nominal": round(total_contribution_nominal),
            "total_contribution_present": round(total_contribution_present),
            "employee_contribution_nominal": round(employee_contribution_nominal),
            "employee_contribution_present": round(employee_contribution_present),
            "yearly_contributions": yearly_contributions,
            "assumptions": {
                "wage_growth_rate": wage_growth_rate,
                "inflation_rate": inflation_rate,
                "a_value_2026": config.A_VALUE_2026,
            },
            "cautions": cautions,
        }
        logger.info(
            "[CALC] 국민연금 계산(가입기간 미달): months=%d, status=%s",
            contribution_months,
            result["status_message"],
        )
        return result

    # 수급 시점의 A값과 B(재평가 기준소득월액)에 임금상승률 반영
    years_to_pension = max(0, pension_start_year - current_year)
    wage_factor_pension = (1.0 + wage_growth_rate) ** years_to_pension
    inflation_factor_pension = (1.0 + inflation_rate) ** years_to_pension

    weighted_const = weighted_const_sum / contribution_months
    a_val_nominal = float(config.A_VALUE_2026) * wage_factor_pension
    b_val_nominal = float(base_income) * wage_factor_pension
    excess_months = max(0, contribution_months - 240)  # n: 20년(240개월) 초과 가입월수

    basic_annual_pension_nominal = (
        weighted_const
        * (a_val_nominal + b_val_nominal)
        * (1.0 + 0.05 * excess_months / 12.0)
    )

    # 가입기간 10~20년(120~239개월)이면 50% + 5% × (가입연수 - 10) 적용
    if contribution_months < 240:
        payment_ratio = 0.50 + 0.05 * ((contribution_months / 12.0) - 10.0)
        annual_pension_nominal = basic_annual_pension_nominal * payment_ratio
    else:
        annual_pension_nominal = basic_annual_pension_nominal

    monthly_pension_nominal = annual_pension_nominal / 12.0

    # 물가상승률로 나눠 오늘 가치(현재가치)로 환산
    annual_pension_present = annual_pension_nominal / inflation_factor_pension
    monthly_pension_present = monthly_pension_nominal / inflation_factor_pension

    result = {
        "eligible": True,
        "status_message": "노령연금 수급 가능",
        "contribution_years": contribution_years,
        "contribution_months": contribution_months,
        "base_income": base_income,
        "pension_start_age": config.PENSION_START_AGE,
        "pension_start_year": pension_start_year,
        "monthly_pension_nominal": round(monthly_pension_nominal),
        "monthly_pension_present": round(monthly_pension_present),
        "annual_pension_nominal": round(annual_pension_nominal),
        "annual_pension_present": round(annual_pension_present),
        "total_contribution_nominal": round(total_contribution_nominal),
        "total_contribution_present": round(total_contribution_present),
        "employee_contribution_nominal": round(employee_contribution_nominal),
        "employee_contribution_present": round(employee_contribution_present),
        "yearly_contributions": yearly_contributions,
        "assumptions": {
            "wage_growth_rate": wage_growth_rate,
            "inflation_rate": inflation_rate,
            "a_value_2026": config.A_VALUE_2026,
            "a_value_at_pension": round(a_val_nominal),
            "years_to_pension": years_to_pension,
            "weighted_proportional_const": round(weighted_const, 6),
        },
        "cautions": cautions,
    }
    logger.info(
        "[CALC] 국민연금 계산 완료: months=%d, monthly_nominal=%d, monthly_present=%d",
        contribution_months,
        result["monthly_pension_nominal"],
        result["monthly_pension_present"],
    )
    return result
