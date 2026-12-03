import json
import logging
import os

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from google import genai
from google.genai import types

import config
import life_calc
import pension_calc
import population_calc
import returns_calc

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

app = Flask(__name__)


@app.route("/", methods=["GET"])
def index():
    """메인 페이지(index.html)를 렌더링한다."""
    logger.info("[REQUEST] GET /")
    return render_template("index.html")


@app.route("/health", methods=["GET"])
def health_check():
    """서버 상태와 Gemini API Key 설정 여부만 반환한다 (키 값 노출 금지)."""
    api_key_configured = bool(os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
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


CHAT_SYSTEM_INSTRUCTION = """너는 '내 노후 연금 시뮬레이터'의 친근한 AI 도우미야. 아래 규칙을 반드시 지켜야 해:
1. 반드시 제공된 [계산 결과 JSON] 안의 숫자만 사용해 설명해. 직접 숫자를 계산하거나 추정하지 마.
2. 답변할 때 기준 가정(임금·물가상승률, 기대수명, 포트폴리오 수익률, 인구 추계 시나리오 등 JSON에 들어있는 가정값)을 함께 밝혀.
3. 제공된 JSON으로 확인할 수 없는 질문에는 반드시 "이 데이터로는 알 수 없다"고 답해.
4. 특정 금융상품·주식·펀드 등 투자 상품을 추천하거나 매수·매도를 권유하지 마.
5. 친근한 말투로 중학생도 이해할 수 있게 쉽고 간결하게 설명해."""


def _compact_chat_context(tab: str, raw_ctx: dict) -> dict:
    """Gemini에게 원자료 전체가 아닌 핵심 계산 결과 요약 JSON만 전달하도록 정제한다."""
    if not isinstance(raw_ctx, dict):
        return {}

    compact = {}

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


@app.route("/api/chat", methods=["POST"])
def api_chat():
    """계산 결과 JSON만 숨은 컨텍스트로 주입해 Gemini API로 설명을 생성한다."""
    try:
        data = request.get_json(silent=True) or {}
        question = str(data.get("question", "")).strip()
        tab = str(data.get("tab", "plan")).strip()
        raw_context = data.get("context") or {}

        if not question:
            return jsonify({"error": "질문을 입력해 주세요."}), 400

        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            return jsonify({"error": "GEMINI_API_KEY가 설정되어 있지 않습니다."}), 503

        gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
        compact_ctx = _compact_chat_context(tab, raw_context)

        if not compact_ctx:
            return jsonify({
                "answer": "먼저 화면에서 계산을 실행해 주세요! 계산 결과가 있어야 그 숫자를 바탕으로 설명해 드릴 수 있어요."
            })

        prompt = (
            f"[계산 결과 JSON]\n{json.dumps(compact_ctx, ensure_ascii=False)}\n\n"
            f"[사용자 질문]\n{question}"
        )

        logger.info("[AI] 요청 시작 | tab=%s, model=%s, ctx_keys=%s", tab, gemini_model, list(compact_ctx.keys()))
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=CHAT_SYSTEM_INSTRUCTION,
                temperature=0.3,
            ),
        )
        answer = (response.text or "").strip()
        if not answer:
            answer = "이 데이터로는 알 수 없다."

        logger.info("[AI] 응답 수신 | tab=%s, answer_len=%d", tab, len(answer))
        return jsonify({"answer": answer, "model": gemini_model})
    except Exception as exc:
        logger.exception("[ERROR] POST /api/chat 처리 중 오류: %s", exc)
        return jsonify({"error": "AI 답변 생성 중 오류가 발생했습니다."}), 500


if __name__ == "__main__":
    logger.info("[SERVER] Flask 개발 서버를 시작합니다 (http://127.0.0.1:5000)")
    app.run(host="127.0.0.1", port=5000, debug=True)
