import json
import logging
import os
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from google import genai
from google.genai import types

import config
import life_calc
import paygo_calc
import pension_calc
import population_calc
import returns_calc

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

app = Flask(
    __name__,
    template_folder=os.path.join(config.BASE_DIR, "templates"),
    static_folder=os.path.join(config.BASE_DIR, "static"),
)


class VercelPathMiddleware:
    """Vercel Serverless rewrite 환경에서 원래 요청 경로(PATH_INFO)를 복원하는 WSGI 미들웨어."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        # 1) vercel.json rewrite (?__path=/$1) 로 전달된 원래 경로 복원
        qs = environ.get("QUERY_STRING", "")
        if qs:
            pairs = parse_qsl(qs, keep_blank_values=True)
            restored_path = None
            remaining = []
            for k, v in pairs:
                if k == "__path" and restored_path is None:
                    restored_path = v
                else:
                    remaining.append((k, v))
            if restored_path is not None:
                environ["PATH_INFO"] = restored_path if restored_path.startswith("/") else f"/{restored_path}"
                environ["QUERY_STRING"] = urlencode(remaining)
                return self.wsgi_app(environ, start_response)

        # 2) 프록시/리라이트 헤더가 있는 경우 원래 경로 복원
        for header in (
            "HTTP_X_FORWARDED_URI",
            "HTTP_X_MATCHED_PATH",
            "HTTP_X_REWRITE_URL",
            "HTTP_X_ORIGINAL_URL",
            "RAW_URI",
            "REQUEST_URI",
            "HTTP_X_VERCEL_FORWARDED_URL",
        ):
            raw = environ.get(header)
            if raw:
                parsed = urlsplit(raw).path if "://" in raw else raw.split("?")[0]
                if parsed and parsed not in ("/api/index.py", "/api/index"):
                    environ["PATH_INFO"] = parsed
                    break
        return self.wsgi_app(environ, start_response)


app.wsgi_app = VercelPathMiddleware(app.wsgi_app)


@app.errorhandler(404)
def handle_404(_err):
    """404 응답을 JSON으로 반환한다."""
    return jsonify({"error": "not found"}), 404


def _warmup_data_caches() -> None:
    """서버 시작 시 data/ 폴더의 엑셀·CSV 파일을 한 번만 읽어 메모리에 캐시한다."""
    try:
        population_calc._load_population_df()
        paygo_calc._load_reform_projection()
        paygo_calc.get_reform_projection("13_43")
        paygo_calc.get_reform_projection("9_40")
        returns_calc.get_asset_returns()
        logger.info("[INIT] 데이터 파일 메모리 캐시 워밍업 완료")
    except Exception as exc:
        logger.warning("[INIT] 데이터 캐시 워밍업 중 오류(요청 시 재시도): %s", exc)


_warmup_data_caches()


@app.route("/", methods=["GET"])
def index():
    """메인 페이지(index.html)를 렌더링한다."""
    logger.info("[REQUEST] GET /")
    return render_template("index.html")


@app.route("/health", methods=["GET"])
def health_check():
    """서버 상태와 Gemini API Key 설정 여부만 반환한다 (키 값 노출 금지)."""
    api_key_configured = bool(os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    logger.info("[REQUEST] GET /health | api_key_configured=%s", api_key_configured)
    return jsonify(
        {
            "status": "ok",
            "api_key_configured": api_key_configured,
            "gemini_model": gemini_model,
        }
    )


@app.route("/api/pension", methods=["POST"])
def api_pension():
    """국민연금 납입액 및 예상 수령액을 계산한다."""
    try:
        data = request.get_json(silent=True) or {}
        birth_year = int(data["birth_year"])
        start_age = int(data["start_age"])
        retire_age = int(data["retire_age"])
        monthly_salary = float(data["monthly_salary"])
        wage_growth_rate = float(data.get("wage_growth_rate", config.DEFAULT_WAGE_GROWTH_RATE))
        inflation_rate = float(data.get("inflation_rate", config.DEFAULT_INFLATION_RATE))

        if retire_age < start_age:
            return jsonify({"error": "은퇴 나이는 취업 나이보다 크거나 같아야 합니다."}), 400
        if monthly_salary < 0:
            return jsonify({"error": "월급은 0원 이상이어야 합니다."}), 400

        logger.info(
            "[REQUEST] POST /api/pension | birth_year=%d, start_age=%d, retire_age=%d, salary=%.0f, wage=%.3f, inf=%.3f",
            birth_year,
            start_age,
            retire_age,
            monthly_salary,
            wage_growth_rate,
            inflation_rate,
        )
        result = pension_calc.calculate_pension(
            birth_year=birth_year,
            start_age=start_age,
            retire_age=retire_age,
            monthly_salary=monthly_salary,
            wage_growth_rate=wage_growth_rate,
            inflation_rate=inflation_rate,
        )
        return jsonify(result)
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("[REQUEST] POST /api/pension 입력 오류: %s", exc)
        return jsonify({"error": f"입력값을 확인해 주세요: {exc}"}), 400
    except Exception as exc:
        logger.exception("[ERROR] POST /api/pension 처리 중 오류: %s", exc)
        return jsonify({"error": "국민연금 계산 중 서버 오류가 발생했습니다."}), 500


@app.route("/api/life", methods=["POST"])
def api_life():
    """월 예상 연금액으로 노후 생활 시뮬레이션을 수행한다."""
    try:
        data = request.get_json(silent=True) or {}
        monthly_pension_present = float(data["monthly_pension_present"])
        monthly_pension_nominal = (
            float(data["monthly_pension_nominal"])
            if data.get("monthly_pension_nominal") is not None
            else None
        )

        logger.info(
            "[REQUEST] POST /api/life | monthly_pension_present=%.0f",
            monthly_pension_present,
        )
        result = life_calc.simulate_living(
            monthly_pension_present=monthly_pension_present,
            monthly_pension_nominal=monthly_pension_nominal,
        )
        return jsonify(result)
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("[REQUEST] POST /api/life 입력 오류: %s", exc)
        return jsonify({"error": f"입력값을 확인해 주세요: {exc}"}), 400
    except Exception as exc:
        logger.exception("[ERROR] POST /api/life 처리 중 오류: %s", exc)
        return jsonify({"error": "생활 시뮬레이션 중 서버 오류가 발생했습니다."}), 500


@app.route("/api/plan", methods=["POST"])
def api_plan():
    """생애주기 자산계획 시뮬레이션을 수행한다."""
    try:
        data = request.get_json(silent=True) or {}
        current_age = int(data["current_age"])
        retire_age = int(data["retire_age"])
        life_expectancy = int(data.get("life_expectancy", config.DEFAULT_LIFE_EXPECTANCY))
        current_assets = float(data.get("current_assets", 0))
        monthly_saving = float(data.get("monthly_saving", 0))
        weights = data.get("weights")
        target_monthly_living = float(
            data.get("target_monthly_living", config.ADEQUATE_LIVING_COST)
        )
        monthly_pension_present = float(data.get("monthly_pension_present", 0))
        inflation_rate = float(data.get("inflation_rate", config.DEFAULT_INFLATION_RATE))
        crisis = bool(data.get("crisis", False))

        if life_expectancy <= current_age:
            return jsonify({"error": "기대수명은 현재 나이보다 커야 합니다."}), 400
        if retire_age < current_age:
            return jsonify({"error": "은퇴 나이는 현재 나이보다 크거나 같아야 합니다."}), 400

        logger.info(
            "[REQUEST] POST /api/plan | age=%d->%d(수명 %d), assets=%.0f, saving=%.0f, target=%.0f, crisis=%s",
            current_age,
            retire_age,
            life_expectancy,
            current_assets,
            monthly_saving,
            target_monthly_living,
            crisis,
        )
        result = life_calc.plan_lifecycle(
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
        return jsonify(result)
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("[REQUEST] POST /api/plan 입력 오류: %s", exc)
        return jsonify({"error": f"입력값을 확인해 주세요: {exc}"}), 400
    except Exception as exc:
        logger.exception("[ERROR] POST /api/plan 처리 중 오류: %s", exc)
        return jsonify({"error": "생애주기 자산계획 계산 중 서버 오류가 발생했습니다."}), 500


@app.route("/api/returns", methods=["GET"])
def api_returns():
    """자산별 장기 평균수익률(CAGR)과 MDD 결과를 반환한다."""
    try:
        logger.info("[REQUEST] GET /api/returns")
        result = returns_calc.get_asset_returns()
        return jsonify(result)
    except Exception as exc:
        logger.exception("[ERROR] GET /api/returns 처리 중 오류: %s", exc)
        return jsonify({"error": "자산 수익률 조회 중 서버 오류가 발생했습니다."}), 500


@app.route("/api/cautions", methods=["GET"])
def api_cautions():
    """단계별 주의사항 문구를 반환한다."""
    logger.info("[REQUEST] GET /api/cautions")
    return jsonify(config.CAUTIONS)


@app.route("/api/assumptions", methods=["GET"])
def api_assumptions():
    """계산 기준, 상수, 가정값, 데이터 기간과 출처를 표 형태로 반환한다 (비밀값 제외)."""
    logger.info("[REQUEST] GET /api/assumptions")
    returns_data = returns_calc.get_asset_returns()
    assets = returns_data["assets"]

    items = [
        {
            "name": "국민연금 보험료율",
            "value": "2026년 9.5% → 매년 0.5%p 인상 → 2033년 이후 13.0% (1988~2025 과거 3%→6%→9%)",
            "unit": "%",
            "source": "국민연금법, 국민연금공단 연금액 산식",
            "base_year": "2026~2033+",
            "is_temp": False,
        },
        {
            "name": "직장가입자 본인부담 비율",
            "value": f"{int(config.EMPLOYEE_CONTRIBUTION_SHARE * 100)}",
            "unit": "% (사용자·근로자 절반씩)",
            "source": "국민연금법 제88조",
            "base_year": "2026",
            "is_temp": False,
        },
        {
            "name": "소득대체율 비례상수",
            "value": f"{config.REPLACEMENT_PROPORTIONAL_CONST} (2026년 이후 43% 기준, 과거 연도별 차등 적용)",
            "unit": "배수",
            "source": "국민연금법, 국민연금공단 연금액 산식",
            "base_year": "1988~2026+",
            "is_temp": False,
        },
        {
            "name": "A값 (전체 가입자 평균소득월액)",
            "value": f"{config.A_VALUE_2026:,}",
            "unit": "원",
            "source": "국민연금공단 2026년 적용 A값 고시",
            "base_year": "2026",
            "is_temp": False,
        },
        {
            "name": "기준소득월액 하한 / 상한",
            "value": f"{config.INCOME_FLOOR:,} ~ {config.INCOME_CEILING:,}",
            "unit": "원",
            "source": "보건복지부 고시 기준소득월액 상·하한 조정",
            "base_year": "2026.7~2027.6",
            "is_temp": False,
        },
        {
            "name": "수급개시 나이 / 의무가입 상한 / 최소 가입기간",
            "value": f"{config.PENSION_START_AGE}세 / {config.MANDATORY_JOIN_MAX_AGE}세 미만 / {config.MIN_CONTRIBUTION_MONTHS}개월(10년)",
            "unit": "세 / 개월",
            "source": "국민연금법 제61조",
            "base_year": "2026",
            "is_temp": False,
        },
        {
            "name": "노후 최소생활비 / 적정생활비",
            "value": f"{config.MIN_LIVING_COST:,} / {config.ADEQUATE_LIVING_COST:,}",
            "unit": "원/월 (개인 기준)",
            "source": "국민연금연구원 제10차 국민노후보장패널조사(KReIS)",
            "base_year": "2023~2024 발표",
            "is_temp": False,
        },
        {
            "name": "노후 소비지출 6대 항목 비중",
            "value": "식비 36.15%, 주거·생활 19.58%, 의료 14.03%, 교통·통신 13.84%, 의류·기타 12.54%, 여가·문화 3.86%",
            "unit": "% (65세이상 전체가구 5년 평균)",
            "source": "국가데이터처(통계청) KOSIS 가계동향조사",
            "base_year": "2021~2025",
            "is_temp": False,
        },
        {
            "name": "기본 임금상승률 / 물가상승률 / 기대수명",
            "value": f"{config.DEFAULT_WAGE_GROWTH_RATE*100:.1f}% / {config.DEFAULT_INFLATION_RATE*100:.1f}% / {config.DEFAULT_LIFE_EXPECTANCY}세",
            "unit": "%/년, 세 (화면에서 변경 가능)",
            "source": "국민연금 재정계산·한국은행 물가목표·통계청 생명표",
            "base_year": "2024~2026",
            "is_temp": False,
        },
        {
            "name": "자산별 수익률 비교 기간",
            "value": f"{config.RETURN_START_YEAR}~{config.RETURN_END_YEAR} (20년, 부동산은 2005-12 대비 2025-12)",
            "unit": "연평균 복리수익률(CAGR)",
            "source": "한국은행 ECOS·한국부동산원·FinanceDataReader(KS11)",
            "base_year": "2006~2025",
            "is_temp": returns_data["has_temp"],
        },
    ]

    for key in ("deposit", "bond", "stock", "real_estate"):
        a = assets[key]
        items.append(
            {
                "name": f"자산 수익률 - {a['label']}",
                "value": f"{a['cagr_pct']:.2f}",
                "unit": "%/년 (명목 CAGR)",
                "source": a["source"],
                "base_year": a["period"],
                "is_temp": a["is_temp"],
            }
        )

    defaults = {
        "wage_growth_pct": round(config.DEFAULT_WAGE_GROWTH_RATE * 100, 1),
        "inflation_rate_pct": round(config.DEFAULT_INFLATION_RATE * 100, 1),
        "life_expectancy": config.DEFAULT_LIFE_EXPECTANCY,
    }
    return jsonify({"items": items, "defaults": defaults})


@app.route("/api/population", methods=["POST"])
def api_population():
    """장래인구추계 시나리오별 노년부양비 및 사용자 65세 도달 연도 강조값을 반환한다."""
    try:
        data = request.get_json(silent=True) or {}
        scenario = str(data.get("scenario", "중위")).strip()
        birth_year_raw = data.get("birth_year")
        birth_year = int(birth_year_raw) if birth_year_raw is not None and str(birth_year_raw).strip() != "" else None
        salary_raw = data.get("salary")
        salary = float(salary_raw) if salary_raw is not None and str(salary_raw).strip() != "" else None

        logger.info("[REQUEST] POST /api/population | scenario=%s, birth_year=%s, salary=%s", scenario, birth_year, salary)
        result = population_calc.calculate_population(scenario=scenario, birth_year=birth_year, monthly_salary=salary)
        return jsonify(result)
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("[REQUEST] POST /api/population 입력 오류: %s", exc)
        return jsonify({"error": f"입력값을 확인해 주세요: {exc}"}), 400
    except Exception as exc:
        logger.exception("[ERROR] POST /api/population 처리 중 오류: %s", exc)
        return jsonify({"error": "인구 지표 계산 중 서버 오류가 발생했습니다."}), 500


def _clamp_num(val, lo, hi, label: str, notes: list[str], is_int: bool = False):
    """숫자를 [lo, hi] 범위로 클램프하고 보정 시 notes에 기록한다."""
    num = float(val)
    if num < lo:
        notes.append(f"{label}을(를) 최소값 {lo:g}으로 보정했어요.")
        num = float(lo)
    elif num > hi:
        notes.append(f"{label}을(를) 최대값 {hi:g}으로 보정했어요.")
        num = float(hi)
    return int(round(num)) if is_int else num


def _exec_get_population(args: dict, raw_ctx: dict) -> dict:
    notes: list[str] = []
    inputs = raw_ctx.get("inputs") or {}
    birth_year_raw = args.get("birth_year")
    year_raw = args.get("year")

    if birth_year_raw is not None:
        birth_year = _clamp_num(birth_year_raw, 1940, 2010, "출생연도", notes, is_int=True)
        target_65 = birth_year + 65
        if target_65 > 2072:
            notes.append("인구추계 자료가 2072년까지라 2072년 기준으로 조회했어요.")
        pop = population_calc.calculate_population(scenario="중위", birth_year=birth_year)
        hl = pop.get("highlight") or {}
        lookup_year = hl.get("year", min(2072, max(2005, target_65)))
    else:
        default_y = 2026
        if year_raw is None:
            by = inputs.get("birth_year")
            default_y = min(2072, max(2005, int(by) + 65)) if by is not None else 2026
        lookup_year = _clamp_num(year_raw if year_raw is not None else default_y, 2005, 2072, "조회 연도", notes, is_int=True)
        pop = population_calc.calculate_population(scenario="중위", birth_year=inputs.get("birth_year"))
        target_65 = None

    row = next((s for s in pop["series"] if s["year"] == lookup_year), pop["series"][-1])
    per_10 = round(row["old_age_dependency_ratio"] / 10.0, 1)
    return {
        "year": row["year"],
        "birth_year": birth_year_raw if birth_year_raw is not None else None,
        "target_65_year": target_65,
        "data_type": row["data_type"],
        "old_age_dependency_ratio_per_100": row["old_age_dependency_ratio"],
        "elderly_per_10_youth": per_10,
        "elderly_per_10_youth_text": f"청년 10명당 노인 약 {per_10}명",
        "working_age_population": row["pop_15_64"],
        "elderly_population": row["pop_65_plus"],
        "source": "통계청 장래인구추계 (중위 추계)",
        "clamped_notes": notes,
    }


def _exec_get_premium_burden(args: dict, raw_ctx: dict) -> dict:
    notes: list[str] = []
    inputs = raw_ctx.get("inputs") or {}
    sal_raw = args.get("salary")
    if sal_raw is None:
        sal_raw = inputs.get("salary", config.A_VALUE_2026)

    sal_num = float(sal_raw)
    if sal_num <= 0:
        sal_num = float(config.A_VALUE_2026)
        notes.append("월급이 0 이하라 기본 A값(3,193,511원)으로 계산했어요.")

    base_income = _clamp_num(sal_num, config.INCOME_FLOOR, config.INCOME_CEILING, "월급", notes, is_int=True)
    year_raw = args.get("year")
    lookup_year = _clamp_num(year_raw if year_raw is not None else 2026, 2026, 2093, "조회 연도", notes, is_int=True)

    paygo = paygo_calc.calculate_paygo(birth_year=None, monthly_salary=base_income)
    depletion_year = paygo["depletion_year"]

    if lookup_year <= 2070:
        total_rate_pct = round(config.get_contribution_rate(lookup_year) * 100.0, 2)
        phase = "기금 소진 전 (법정 보험료율)"
        basis_year = lookup_year
    else:
        # 2071년 기금 소진 이후는 CSV 공식 연도(2079년 39.2%, 2093년 33.6%) 중 가장 가까운 연도 사용 (보간 금지)
        post_candidates = [r for r in paygo["chart_series"] if r["phase"] == "소진 후"]
        nearest = min(post_candidates, key=lambda r: abs(r["year"] - lookup_year))
        total_rate_pct = nearest["total_rate_pct"]
        phase = f"기금 소진({depletion_year}년) 후 필요 보험료율"
        basis_year = nearest["year"]
        if basis_year != lookup_year:
            notes.append(f"소진 후 연도는 보간 없이 가장 가까운 공식 추계 연도({basis_year}년) 기준을 사용했어요.")

    emp_rate_pct = round(total_rate_pct * config.EMPLOYEE_CONTRIBUTION_SHARE, 4)
    emp_monthly_won = round(base_income * (emp_rate_pct / 100.0))

    return {
        "requested_year": lookup_year,
        "basis_year": basis_year,
        "depletion_year": depletion_year,
        "phase": phase,
        "input_salary_won": round(sal_num),
        "base_income_won": base_income,
        "total_rate_pct": total_rate_pct,
        "employee_rate_pct": emp_rate_pct,
        "employee_monthly_won": emp_monthly_won,
        "employee_monthly_man_won": round(emp_monthly_won / 10000.0, 1),
        "source": "국민연금법 · 보건복지부 연금개혁 Q&A(13·43 기준)",
        "clamped_notes": notes,
    }


def _exec_get_reform_projection(args: dict, raw_ctx: dict) -> dict:
    scen = str(args.get("scenario", "13_43")).strip()
    if scen not in ("13_43", "9_40"):
        scen = "13_43"
    return paygo_calc.get_reform_projection(scenario=scen)


def _exec_run_pension(args: dict, raw_ctx: dict) -> dict:
    notes: list[str] = []
    inputs = raw_ctx.get("inputs") or {}
    birth_year = _clamp_num(inputs.get("birth_year", 2005), 1940, 2010, "출생연도", notes, is_int=True)
    retire_age = _clamp_num(inputs.get("retire_age", 60), 40, 75, "은퇴 나이", notes, is_int=True)

    sal_raw = args.get("salary") if args.get("salary") is not None else inputs.get("monthly_salary", 3500000)
    salary = _clamp_num(sal_raw, config.INCOME_FLOOR, config.INCOME_CEILING, "월급", notes, is_int=True)

    max_start = max(18, min(59, retire_age - 1))
    start_raw = args.get("job_start_age") if args.get("job_start_age") is not None else inputs.get("start_age", 27)
    job_start_age = _clamp_num(start_raw, 18, max_start, "취업 나이", notes, is_int=True)

    wg_raw = args.get("wage_growth") if args.get("wage_growth") is not None else inputs.get("wage_growth_pct", config.DEFAULT_WAGE_GROWTH_RATE * 100.0)
    wage_growth_pct = _clamp_num(wg_raw, 0.0, 15.0, "연 임금상승률(%)", notes, is_int=False)

    inf_pct = _clamp_num(inputs.get("inflation_rate_pct", config.DEFAULT_INFLATION_RATE * 100.0), 1.0, 4.0, "연 물가상승률(%)", notes, is_int=False)

    res = pension_calc.calculate_pension(
        birth_year=birth_year,
        start_age=job_start_age,
        retire_age=retire_age,
        monthly_salary=salary,
        wage_growth_rate=wage_growth_pct / 100.0,
        inflation_rate=inf_pct / 100.0,
    )
    pension_years = max(0, config.DEFAULT_LIFE_EXPECTANCY - config.PENSION_START_AGE)
    total_25y_present = round(res["monthly_pension_present"] * 12 * pension_years)
    return {
        "monthly_pension_present": res["monthly_pension_present"],
        "total_pension_25y_present": total_25y_present,
        "monthly_pension_nominal": res["monthly_pension_nominal"],
        "pension_start_year": res["pension_start_year"],
        "contribution_months": res["contribution_months"],
        "used_params": {
            "birth_year": birth_year,
            "salary": salary,
            "job_start_age": job_start_age,
            "retire_age": retire_age,
            "wage_growth_pct": wage_growth_pct,
            "inflation_rate_pct": inf_pct,
        },
        "clamped_notes": notes,
    }


def _exec_run_scenario(args: dict, raw_ctx: dict) -> dict:
    notes: list[str] = []
    inputs = raw_ctx.get("inputs") or {}
    pension_ctx = raw_ctx.get("pension") or {}

    current_age = _clamp_num(inputs.get("current_age", 21), 18, 70, "현재 나이", notes, is_int=True)
    retire_raw = args.get("retire_age") if args.get("retire_age") is not None else inputs.get("retire_age", 60)
    retire_age = _clamp_num(retire_raw, max(current_age, 40), 75, "은퇴 나이", notes, is_int=True)

    sav_raw = args.get("monthly_saving") if args.get("monthly_saving") is not None else inputs.get("monthly_saving", 300000)
    monthly_saving = _clamp_num(sav_raw, 0, 20_000_000, "월 추가 저축액", notes, is_int=True)

    ast_raw = args.get("current_assets") if args.get("current_assets") is not None else inputs.get("current_assets", 10_000_000)
    current_assets = _clamp_num(ast_raw, 0, 10_000_000_000, "현재 모아둔 자산", notes, is_int=True)

    liv_raw = args.get("living_cost") if args.get("living_cost") is not None else inputs.get("target_monthly_living", config.ADEQUATE_LIVING_COST)
    living_cost = _clamp_num(liv_raw, 0, 20_000_000, "목표 노후 월 생활비", notes, is_int=True)

    pen_raw = args.get("pension")
    if pen_raw is None:
        pen_raw = inputs.get("monthly_pension_present") or pension_ctx.get("monthly_pension_present") or 0
    monthly_pension_present = _clamp_num(pen_raw, 0, 10_000_000, "월 국민연금(오늘 가치)", notes, is_int=True)

    inf_raw = args.get("inflation") if args.get("inflation") is not None else inputs.get("inflation_rate_pct", config.DEFAULT_INFLATION_RATE * 100.0)
    inflation_pct = _clamp_num(inf_raw, 1.0, 4.0, "연 물가상승률(%)", notes, is_int=False)

    w_in = args.get("weights") if isinstance(args.get("weights"), dict) else (inputs.get("weights") or {"deposit": 40, "bond": 20, "stock": 40})
    w_dep = max(0.0, float(w_in.get("deposit", 0)))
    w_bond = max(0.0, float(w_in.get("bond", 0)))
    w_stock = max(0.0, float(w_in.get("stock", 0)))
    w_sum = w_dep + w_bond + w_stock
    if w_sum <= 0:
        weights_norm = {"deposit": 40.0, "bond": 20.0, "stock": 40.0}
        notes.append("자산 비중 합계가 0이라 기본값(40/20/40)으로 계산했어요.")
    else:
        weights_norm = {
            "deposit": round(w_dep / w_sum * 100.0, 1),
            "bond": round(w_bond / w_sum * 100.0, 1),
            "stock": round(max(0.0, 100.0 - round(w_dep / w_sum * 100.0, 1) - round(w_bond / w_sum * 100.0, 1)), 1),
        }

    glide = str(args.get("glide", "none")).strip()
    if glide not in ("none", "100_minus_age", "target_at_retire"):
        glide = "none"

    target_stock_raw = args.get("target_stock_at_retire")
    target_stock_at_retire = (
        _clamp_num(target_stock_raw, 0, 100, "은퇴 시 목표 주식 비중(%)", notes, is_int=False)
        if target_stock_raw is not None
        else None
    )

    crisis_val = args.get("crisis")
    crisis = bool(inputs.get("crisis", True)) if crisis_val is None else bool(crisis_val)
    crisis_age_raw = args.get("crisis_age")
    crisis_age = (
        _clamp_num(crisis_age_raw, retire_age, 80, "위기 발생 나이", notes, is_int=True)
        if crisis_age_raw is not None
        else retire_age
    )

    res = life_calc.run_chat_scenario(
        current_age=current_age,
        retire_age=retire_age,
        current_assets=current_assets,
        monthly_saving=monthly_saving,
        weights=weights_norm,
        target_monthly_living=living_cost,
        monthly_pension_present=monthly_pension_present,
        inflation_rate=inflation_pct / 100.0,
        glide=glide,
        target_stock_at_retire=target_stock_at_retire,
        crisis=crisis,
        crisis_age=crisis_age,
    )
    res["used_params"] = {
        "current_age": current_age,
        "retire_age": retire_age,
        "current_assets": current_assets,
        "monthly_saving": monthly_saving,
        "living_cost": living_cost,
        "weights_pct": weights_norm,
        "monthly_pension_present": monthly_pension_present,
        "inflation_rate_pct": inflation_pct,
        "glide": glide,
        "target_stock_at_retire": target_stock_at_retire,
        "crisis": crisis,
        "crisis_age": crisis_age if crisis else None,
    }
    res["평상시_90세_잔액"] = res.get("final_balance_present", 0)
    res["평상시_소진나이"] = res.get("depletion_age")
    res["평상시_부족액"] = res.get("shortfall_present", 0)
    res["위기시_90세_잔액"] = res.get("crisis_final_balance_present", 0)
    res["위기시_소진나이"] = res.get("crisis_depletion_age")
    res["위기시_부족액"] = res.get("crisis_shortfall_present", 0)
    res["위기_손실액"] = res.get("crisis_loss_present", 0)
    res["은퇴시_자산합계"] = res.get("at_retire_balance_present", 0)
    res["은퇴시_비중"] = res.get("at_retire_weights_pct")
    res["필요_월_저축"] = res.get("required_monthly_saving", 0)
    res["clamped_notes"] = notes
    return res


_TOOL_DECLS = {
    "get_population": types.FunctionDeclaration(
        name="get_population",
        description="특정 연도 또는 출생연도(65세 도달 연도 기준)의 통계청 장래인구추계 노년부양비, 청년 10명당 부양 노인 수, 총인구·생산연령인구·65세 이상 인구를 조회합니다.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "year": types.Schema(type=types.Type.INTEGER, description="조회할 연도 (2005~2072)"),
                "birth_year": types.Schema(type=types.Type.INTEGER, description="출생연도 (1940~2010, 입력 시 65세 도달 연도 기준으로 조회)"),
            },
        ),
    ),
    "get_premium_burden": types.FunctionDeclaration(
        name="get_premium_burden",
        description="월급(세전)과 연도 기준으로 국민연금 보험료율(2071년 소진 전 법정 vs 소진 후 필요 보험료율)과 직장인 본인 월 부담액을 계산합니다.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "salary": types.Schema(type=types.Type.NUMBER, description="세전 월급 (원, 미입력 시 기본 A값 3,193,511원)"),
                "year": types.Schema(type=types.Type.INTEGER, description="조회 연도 (2026~2093)"),
            },
        ),
    ),
    "get_reform_projection": types.FunctionDeclaration(
        name="get_reform_projection",
        description="보건복지부 연금개혁 Q&A 대안별 재정전망 CSV 값을 조회합니다 ('13_43': 개혁후 13%·43%, '9_40': 개혁전 9%·40%).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "scenario": types.Schema(type=types.Type.STRING, description="'13_43' 또는 '9_40'"),
            },
            required=["scenario"],
        ),
    ),
    "run_scenario": types.FunctionDeclaration(
        name="run_scenario",
        description="은퇴 나이, 월 저축액, 현재 자산, 목표 생활비, 자산 비중, 글라이드 패스(리밸런싱), 위기 시점 등을 바꿔 노후 자산 시뮬레이션을 실행합니다. 생략한 파라미터는 현재 화면 입력값을 사용합니다.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "retire_age": types.Schema(type=types.Type.INTEGER, description="은퇴 나이 (현재 나이~75)"),
                "monthly_saving": types.Schema(type=types.Type.NUMBER, description="월 추가 저축액 (원)"),
                "current_assets": types.Schema(type=types.Type.NUMBER, description="현재 모아둔 자산 (원)"),
                "living_cost": types.Schema(type=types.Type.NUMBER, description="목표 노후 월 생활비 (오늘 가치, 원)"),
                "weights": types.Schema(
                    type=types.Type.OBJECT,
                    description="자산 배분 비중 (예금/채권/주식, 합계 100)",
                    properties={
                        "deposit": types.Schema(type=types.Type.NUMBER),
                        "bond": types.Schema(type=types.Type.NUMBER),
                        "stock": types.Schema(type=types.Type.NUMBER),
                    },
                ),
                "pension": types.Schema(type=types.Type.NUMBER, description="예상 월 국민연금 수령액 (오늘 가치, 원)"),
                "glide": types.Schema(type=types.Type.STRING, description="'none' | '100_minus_age' | 'target_at_retire'"),
                "target_stock_at_retire": types.Schema(type=types.Type.NUMBER, description="glide='target_at_retire'일 때 은퇴 시 목표 주식 비중 (0~100%)"),
                "crisis": types.Schema(type=types.Type.BOOLEAN, description="위기 시나리오(주식 -54.5% 폭락) 포함 여부"),
                "crisis_age": types.Schema(type=types.Type.INTEGER, description="위기 발생 나이 (은퇴 나이~80, 기본값은 은퇴 직후)"),
                "inflation": types.Schema(type=types.Type.NUMBER, description="연 물가상승률 (1~4%)"),
            },
        ),
    ),
    "run_pension": types.FunctionDeclaration(
        name="run_pension",
        description="월급·취업 나이·임금상승률을 바꿔 예상 국민연금(오늘 가치 월 수령액 및 25년 총액)을 계산합니다.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "salary": types.Schema(type=types.Type.NUMBER, description="세전 월급 (원)"),
                "job_start_age": types.Schema(type=types.Type.INTEGER, description="취업 나이 (18~59)"),
                "wage_growth": types.Schema(type=types.Type.NUMBER, description="연 임금상승률 (%, 예: 3.4)"),
            },
        ),
    ),
}

_TOOL_EXECUTORS = {
    "get_population": _exec_get_population,
    "get_premium_burden": _exec_get_premium_burden,
    "get_reform_projection": _exec_get_reform_projection,
    "run_scenario": _exec_run_scenario,
    "run_pension": _exec_run_pension,
}


def _compact_chat_context(tab: str, raw_ctx: dict) -> dict:
    """Gemini에게 원자료 전체가 아닌 핵심 계산 결과 요약 JSON만 전달하도록 정제한다."""
    if not isinstance(raw_ctx, dict):
        return {}

    compact = {}

    if isinstance(raw_ctx.get("inputs"), dict):
        compact["inputs"] = raw_ctx["inputs"]

    if tab == "population" and isinstance(raw_ctx.get("population"), dict):
        pop = raw_ctx["population"]
        key_years = {2005, 2021, 2025, 2026, 2050, 2072}
        if isinstance(pop.get("highlight"), dict) and pop["highlight"].get("year"):
            key_years.add(pop["highlight"]["year"])
        series = [
            s for s in (pop.get("series") or [])
            if s.get("year") in key_years
        ]
        compact["population"] = {
            "scenario": pop.get("scenario"),
            "period": pop.get("period"),
            "unit": "생산연령인구(15~64세) 100명당 고령인구(65세 이상) 명",
            "highlight_65": pop.get("highlight"),
            "key_years": series,
        }
        return compact

    if isinstance(raw_ctx.get("pension"), dict):
        p = dict(raw_ctx["pension"])
        p.pop("yearly_contributions", None)
        compact["pension"] = p

    if isinstance(raw_ctx.get("life"), dict):
        compact["life"] = raw_ctx["life"]

    if isinstance(raw_ctx.get("plan"), dict):
        pl = dict(raw_ctx["plan"])
        if isinstance(pl.get("timeline"), list):
            pl["timeline_sample"] = [
                t for t in pl["timeline"]
                if t.get("age") in {pl.get("current_age"), pl.get("retire_age"), pl.get("pension_start_age"), pl.get("depletion_age"), pl.get("life_expectancy")}
                or (t.get("age", 0) % 10 == 0)
            ]
            pl.pop("timeline", None)
        if isinstance(pl.get("crisis_comparison"), dict):
            cc = dict(pl["crisis_comparison"])
            for side in ("normal", "crisis"):
                if isinstance(cc.get(side), dict):
                    cc[side] = {k: v for k, v in cc[side].items() if k != "timeline"}
            pl["crisis_comparison"] = cc
        compact["plan"] = pl

    if isinstance(raw_ctx.get("returns"), dict):
        ret = raw_ctx["returns"]
        compact["returns"] = {
            "period": ret.get("period"),
            "assets": {
                k: {
                    "label": v.get("label"),
                    "cagr_pct": v.get("cagr_pct"),
                    "is_temp": v.get("is_temp"),
                }
                for k, v in (ret.get("assets") or {}).items()
                if k in {"deposit", "bond", "stock"}
            },
            "mdd": {
                k: {
                    "label": v.get("label"),
                    "mdd_pct": v.get("mdd_pct"),
                    "recovery_months": v.get("recovery_months"),
                    "note": v.get("note"),
                }
                for k, v in (ret.get("mdd") or {}).items()
                if k in {"deposit", "bond", "stock"}
            },
        }

    return compact


def _find_unseen_numbers(answer: str, allowed_blob: str) -> list[str]:
    """답변 속 숫자 중 도구 결과·컨텍스트·상품팩트에 없는 숫자를 찾는다."""
    plain = allowed_blob.replace(",", "")
    allowed_ints = {int(x) for x in re.findall(r"\b\d+\b", plain)}
    allowed_common = {
        "1", "2", "3", "4", "5", "10", "55", "60", "65", "80", "90", "100",
        "2008", "2026", "2055", "2056", "2064", "2071", "2072", "54.5",
    }

    unseen: list[str] = []
    masked_spans: list[tuple[int, int]] = []

    # 1) 'X억 Y만 원' / 'X억 원' / 'Y만 원' 표기 검증 (버림·반올림 둘 다 허용)
    for m in re.finditer(r"(\d+(?:,\d{3})*)\s*억(?:\s*(\d+(?:,\d{3})*)\s*만)?\s*원?", answer):
        eok = int(m.group(1).replace(",", ""))
        man = int(m.group(2).replace(",", "")) if m.group(2) else 0
        man_total = eok * 10_000 + man
        matched = any(
            (a // 10_000 == man_total or round(a / 10_000) == man_total)
            if m.group(2)
            else (round(a / 100_000_000) == eok or a // 100_000_000 == eok)
            for a in allowed_ints
            if a >= 100_000_000
        )
        if not matched:
            unseen.append(m.group(0).strip())
        masked_spans.append(m.span())

    for m in re.finditer(r"(\d+(?:,\d{3})*)\s*만\s*원?", answer):
        if any(s <= m.start() and m.end() <= e for s, e in masked_spans):
            continue
        man_total = int(m.group(1).replace(",", ""))
        matched = any(
            (a // 10_000 == man_total or round(a / 10_000) == man_total)
            for a in allowed_ints
            if a >= 10_000
        )
        if not matched:
            unseen.append(m.group(0).strip())
        masked_spans.append(m.span())

    # 2) 나머지 숫자 검증: 4자리 이상 원 단위 금액은 콤마 제거 후 '정확히 일치'만 통과
    for m in re.finditer(r"\d+(?:,\d{3})*(?:\.\d+)?", answer):
        if any(s <= m.start() and m.end() <= e for s, e in masked_spans):
            continue
        raw = m.group(0)
        clean = raw.replace(",", "")
        if clean in allowed_common or clean in plain:
            continue
        digits_only = clean.replace(".", "")
        if len(digits_only) >= 2:
            unseen.append(raw)

    return unseen


def _has_scenario_change_signal(question: str) -> bool:
    """②탭 질문에 조건 변경·시뮬레이션 신호가 있는지 판별한다."""
    keywords = ("은퇴", "저축", "월급", "생활비", "비중", "주식", "위기", "폭락", "늦추", "줄이", "늘리", "바꾸", "당기", "미루")
    if any(kw in question for kw in keywords):
        return True
    return bool(re.search(r"\d+\s*(?:세|살|만\s*원|만원|%|년)", question))


@app.route("/api/chat", methods=["POST"])
def api_chat():
    """Gemini Function Calling으로 Python 계산 도구를 호출해 설명·상담 답변을 생성한다."""
    executed_tools: list[dict] = []
    chat_stage = "요청 준비"
    try:
        data = request.get_json(silent=True) or {}
        question = str(data.get("question", "")).strip()
        tab = str(data.get("tab", "plan")).strip()
        if tab not in config.CHAT_BOTS:
            tab = "plan"
        raw_context = data.get("context") or {}
        history = data.get("history") or []

        if not question:
            return jsonify({"error": "질문을 입력해 주세요."}), 400

        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            return jsonify({"error": "GEMINI_API_KEY가 설정되어 있지 않습니다."}), 503

        gemini_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
        bot_cfg = config.CHAT_BOTS[tab]
        compact_ctx = _compact_chat_context(tab, raw_context)

        if not compact_ctx:
            return jsonify({
                "answer": "먼저 화면에서 계산을 실행해 주세요! 계산 결과가 있어야 그 숫자를 바탕으로 설명해 드릴 수 있어요."
            })

        tool_decls = [_TOOL_DECLS[name] for name in bot_cfg["tools"] if name in _TOOL_DECLS]
        gen_cfg = types.GenerateContentConfig(
            system_instruction=bot_cfg["system_prompt"],
            temperature=bot_cfg["temperature"],
            tools=[types.Tool(function_declarations=tool_decls)],
        )

        contents = []
        if isinstance(history, list):
            for h in history[-6:]:
                if isinstance(h, dict) and h.get("role") in ("user", "model") and h.get("text"):
                    contents.append(
                        types.Content(
                            role=h["role"],
                            parts=[types.Part.from_text(text=str(h["text"]))],
                        )
                    )

        user_prompt = (
            f"[현재 화면 입력 및 계산 요약 JSON]\n{json.dumps(compact_ctx, ensure_ascii=False)}\n\n"
            f"[사용자 질문]\n{question}"
        )
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)]))

        logger.info("[AI] 요청 시작 | tab=%s, model=%s, ctx_keys=%s", tab, gemini_model, list(compact_ctx.keys()))
        client = genai.Client(api_key=api_key)

        def _gen_with_retry(cfg_override=None):
            use_cfg = cfg_override or gen_cfg
            for attempt in range(2):
                try:
                    return client.models.generate_content(
                        model=gemini_model,
                        contents=contents,
                        config=use_cfg,
                    )
                except Exception as api_exc:
                    err_str = str(api_exc)
                    err_code = getattr(api_exc, "code", None)
                    is_transient = err_code in (500, 502, 503, 504) or any(
                        code in err_str for code in ("503", "UNAVAILABLE", "502", "504")
                    )
                    if is_transient and attempt == 0:
                        logger.warning(
                            "[AI-RETRY] 일시 오류로 1회 재시도 | stage=%s, type=%s",
                            chat_stage,
                            type(api_exc).__name__,
                        )
                        time.sleep(1.5)
                        continue
                    raise

        chat_stage = "초기 모델 호출 (도구 0회)"
        response = _gen_with_retry()

        tool_results_log: list[dict] = []
        max_calls = int(bot_cfg.get("max_tool_calls", 3))

        def _execute_fc_list(fn_calls_list):
            resp_parts = []
            for fc in fn_calls_list:
                if len(executed_tools) >= max_calls:
                    break
                fn_name = fc.name
                fn_args = dict(fc.args) if fc.args else {}
                logger.info("[AI-TOOL] tab=%s, tool=%s, args=%s", tab, fn_name, fn_args)
                executor = _TOOL_EXECUTORS.get(fn_name)
                decl = _TOOL_DECLS.get(fn_name)
                allowed_params = (
                    set(decl.parameters.properties.keys())
                    if decl and decl.parameters and decl.parameters.properties
                    else set()
                )
                unknown_params = sorted(set(fn_args.keys()) - allowed_params)
                if executor is None:
                    tool_result = {"error": f"지원하지 않는 도구입니다: {fn_name}"}
                elif unknown_params:
                    extra_hint = " (월급·취업나이·임금상승률 질문은 run_pension을 먼저 호출하세요)" if fn_name == "run_scenario" and "salary" in unknown_params else ""
                    tool_result = {
                        "error": f"{fn_name}에는 {unknown_params} 파라미터가 없어요. 사용 가능한 파라미터: {sorted(allowed_params)}{extra_hint}"
                    }
                else:
                    tool_result = executor(fn_args, raw_context)
                executed_tools.append({"name": fn_name, "args": fn_args})
                tool_results_log.append({"name": fn_name, "result": tool_result})
                resp_parts.append(
                    types.Part.from_function_response(
                        name=fn_name,
                        response={"result": tool_result},
                    )
                )
            return resp_parts

        for _ in range(max_calls):
            cand = response.candidates[0] if getattr(response, "candidates", None) else None
            parts = cand.content.parts if cand and cand.content and cand.content.parts else []
            fn_calls = [p.function_call for p in parts if getattr(p, "function_call", None)]
            if not fn_calls:
                break

            contents.append(cand.content)
            chat_stage = f"{len(executed_tools) + 1}번째 도구 실행 중"
            resp_parts = _execute_fc_list(fn_calls)
            if not resp_parts:
                break
            contents.append(types.Content(role="user", parts=resp_parts))
            chat_stage = f"도구 {len(executed_tools)}회 실행 후 모델 호출"
            response = _gen_with_retry()

        answer = (response.text or "").strip()

        # 1) 도구 호출이 0회일 때: ②탭 조건 변경 신호가 있거나 컨텍스트 외 숫자가 있으면, 환각 초안은 버리고 mode='ANY'로 재시도 1회
        if len(executed_tools) == 0 and answer:
            force_signal = tab == "plan" and _has_scenario_change_signal(question)
            base_blob = json.dumps(compact_ctx, ensure_ascii=False) + json.dumps(config.PRODUCT_FACTS, ensure_ascii=False)
            unseen = _find_unseen_numbers(answer, base_blob)
            if force_signal or unseen:
                logger.info("[AI-RETRY] 도구 0회 재시도(mode=ANY) | signal=%s, unseen=%s", force_signal, unseen[:3])
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text="조건 변경이나 시나리오 비교가 포함된 질문입니다. 반드시 도구를 직접 호출해 계산된 숫자로 다시 답해 주세요.")],
                    )
                )
                forced_cfg = types.GenerateContentConfig(
                    system_instruction=bot_cfg["system_prompt"],
                    temperature=bot_cfg["temperature"],
                    tools=[types.Tool(function_declarations=tool_decls)],
                    tool_config=types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(mode="ANY")
                    ),
                )
                chat_stage = "도구 미호출 재시도(mode=ANY)"
                response = _gen_with_retry(forced_cfg)
                for _ in range(max_calls):
                    cand = response.candidates[0] if getattr(response, "candidates", None) else None
                    parts = cand.content.parts if cand and cand.content and cand.content.parts else []
                    fn_calls = [p.function_call for p in parts if getattr(p, "function_call", None)]
                    if not fn_calls or len(executed_tools) >= max_calls:
                        break
                    contents.append(cand.content)
                    chat_stage = f"재시도 중 {len(executed_tools) + 1}번째 도구 실행"
                    resp_parts = _execute_fc_list(fn_calls)
                    if not resp_parts:
                        break
                    contents.append(types.Content(role="user", parts=resp_parts))
                    chat_stage = f"재시도 도구 {len(executed_tools)}회 실행 후 모델 호출"
                    response = _gen_with_retry()
                answer = (response.text or "").strip()

        # 2) 최종 답변 숫자 검증: 도구 결과·컨텍스트·상품팩트에 없는 숫자가 있으면 1회 재생성, 그래도 남으면 문장 교체
        if answer:
            allowed_blob = (
                json.dumps(compact_ctx, ensure_ascii=False)
                + json.dumps(tool_results_log, ensure_ascii=False)
                + json.dumps(config.PRODUCT_FACTS, ensure_ascii=False)
            )
            unseen_final = _find_unseen_numbers(answer, allowed_blob)
            if unseen_final:
                logger.info("[AI-AUDIT] 답변 내 미확인 숫자 감지(%s) -> 1회 재생성", unseen_final[:5])
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(
                                text=f"방금 답변에 계산 결과에 없는 숫자({', '.join(unseen_final[:3])})가 들어갔어요. 반드시 방금 받은 도구 결과와 현재 계산 결과에 있는 숫자만 사용해서 다시 답해 주세요."
                            )
                        ],
                    )
                )
                chat_stage = "숫자 검증 재생성 호출"
                regen_resp = _gen_with_retry()
                regen_ans = (regen_resp.text or "").strip()
                if regen_ans:
                    answer = regen_ans
                    unseen_after = _find_unseen_numbers(answer, allowed_blob)
                    if unseen_after:
                        logger.warning("[AI-AUDIT] 재생성 후에도 미확인 숫자 잔존(%s) -> 문장 대체", unseen_after[:5])
                        lines = answer.splitlines()
                        cleaned_lines = []
                        for ln in lines:
                            if _find_unseen_numbers(ln, allowed_blob):
                                cleaned_lines.append("계산 결과를 다시 확인해 주세요.")
                            else:
                                cleaned_lines.append(ln)
                        answer = "\n".join(cleaned_lines)

        if not answer:
            answer = "이 계산기로는 알 수 없어요."

        logger.info("[AI] 응답 수신 | tab=%s, tools=%d, answer_len=%d", tab, len(executed_tools), len(answer))
        return jsonify({
            "answer": answer,
            "model": gemini_model,
            "tool_calls": executed_tools,
            "tool_results": tool_results_log,
        })
    except Exception as exc:
        err_code = getattr(exc, "code", None)
        err_str = str(exc)
        logger.exception(
            "[ERROR] POST /api/chat 처리 중 오류 | type=%s, stage=%s, tool_calls=%d, msg=%s",
            type(exc).__name__,
            chat_stage,
            len(executed_tools),
            err_str,
        )
        if err_code == 429 or "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
            return jsonify({"error": "AI 사용량이 많아 잠시 후 다시 시도해 주세요"}), 429
        return jsonify({"error": "AI 답변 생성 중 오류가 발생했습니다."}), 500


if __name__ == "__main__":
    logger.info("[SERVER] Flask 개발 서버를 시작합니다 (http://127.0.0.1:5000)")
    app.run(host="127.0.0.1", port=5000, debug=True)
