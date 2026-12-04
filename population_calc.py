"""
장래인구추계(KOSIS) 기반 노년부양비 및 노인 1명당 생산연령인구 계산 모듈.
- data/population_projection*.xlsx (또는 .csv)를 읽는다.
- 고위·저위 추계의 2005~2021년 '-' 구간은 중위 추계(확정인구) 값으로 채운다.
- 2021년까지는 "실적", 2022년부터는 "추계" 플래그를 부여한다.
- 직접 계산한 노년부양비와 파일 내 노년부양비 행의 차이를 검증한다.
"""

import glob
import logging
import os

import pandas as pd

import config
import paygo_calc

logger = logging.getLogger(__name__)

_POP_DF_CACHE: pd.DataFrame | None = None

SCENARIO_KEYWORDS = {
    "중위": "중위 추계",
    "고위": "고위 추계",
    "저위": "저위 추계",
}

ACTUAL_END_YEAR = 2021


def _find_population_file(data_dir: str = config.DATA_DIR) -> str | None:
    """data 폴더에서 population_projection 파일을 찾는다."""
    for pattern in (
        os.path.join(data_dir, "population_projection*.xlsx"),
        os.path.join(data_dir, "population_projection*.csv"),
    ):
        matches = sorted(glob.glob(pattern))
        if matches:
            return matches[0]
    return None


def _load_population_df(data_dir: str = config.DATA_DIR) -> tuple[pd.DataFrame, str]:
    """장래인구추계 파일을 로드하고 가정별 열을 ffill 처리해 반환한다."""
    global _POP_DF_CACHE
    path = _find_population_file(data_dir)
    if not path:
        raise FileNotFoundError("data 폴더에 population_projection 파일이 없습니다.")

    if _POP_DF_CACHE is not None and data_dir == config.DATA_DIR:
        return _POP_DF_CACHE, os.path.basename(path)

    ext = os.path.splitext(path)[1].lower()
    if ext == ".xlsx":
        df = pd.read_excel(path, sheet_name="데이터", header=0)
    else:
        df = None
        for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
            try:
                raw = pd.read_csv(path, encoding=enc, header=None)
                header_idx = 0
                for idx in range(min(10, len(raw))):
                    row_str = " ".join(raw.iloc[idx].astype(str).tolist())
                    if "2005" in row_str or "가정별" in row_str:
                        header_idx = idx
                        break
                df = pd.read_csv(path, encoding=enc, header=header_idx)
                break
            except Exception:
                continue
        if df is None:
            raise ValueError("인구 CSV 파일을 읽을 수 없습니다.")

    df = df.copy()
    df["가정별"] = df["가정별"].ffill().astype(str).str.strip()
    df["인구구조,부양비별"] = df["인구구조,부양비별"].astype(str).str.strip()

    logger.info("[DATA] %s 로드 완료 | 전체=%d행, %d열", os.path.basename(path), len(df), len(df.columns))
    if data_dir == config.DATA_DIR:
        _POP_DF_CACHE = df
    return df, os.path.basename(path)


def _extract_row_series(df: pd.DataFrame, scenario_prefix: str, metric_name: str, year_cols: list[str]) -> pd.Series:
    """특정 시나리오·지표 행의 연도별 값을 float Series로 추출한다('-'는 NaN)."""
    mask = df["가정별"].str.startswith(scenario_prefix) & (df["인구구조,부양비별"] == metric_name)
    matched = df[mask]
    if matched.empty:
        raise ValueError(f"시나리오 '{scenario_prefix}'의 '{metric_name}' 행을 찾을 수 없습니다.")
    row = matched.iloc[0][year_cols]
    return pd.to_numeric(row.replace("-", pd.NA), errors="coerce")


def verify_old_age_dependency(
    calculated_series: list[dict],
    file_ratio_series: pd.Series,
    median_file_ratio_series: pd.Series,
) -> dict:
    """직접 계산한 노년부양비와 파일 내 노년부양비 행의 차이를 검증한다."""
    diffs = []
    for item in calculated_series:
        y_str = str(item["year"])
        file_val = file_ratio_series.get(y_str)
        if pd.isna(file_val):
            file_val = median_file_ratio_series.get(y_str)
        if pd.notna(file_val):
            diff = abs(item["old_age_dependency_ratio"] - float(file_val))
            diffs.append({"year": item["year"], "diff": round(diff, 4)})

    max_entry = max(diffs, key=lambda x: x["diff"]) if diffs else {"year": None, "diff": 0.0}
    mean_diff = round(sum(d["diff"] for d in diffs) / len(diffs), 4) if diffs else 0.0
    return {
        "compared_years": len(diffs),
        "max_diff": max_entry["diff"],
        "max_diff_year": max_entry["year"],
        "mean_diff": mean_diff,
        "within_rounding_tolerance": max_entry["diff"] <= 0.1,
    }


def calculate_population(
    scenario: str = "중위",
    birth_year: int | None = None,
    monthly_salary: float | None = None,
    data_dir: str = config.DATA_DIR,
) -> dict:
    """
    시나리오(중위/고위/저위)별 연도별 노년부양비와 노인 1명당 생산연령인구 수를 계산한다.
    고위·저위의 2005~2021년 '-' 구간은 중위 추계(확정인구)로 채운다.
    """
    if scenario not in SCENARIO_KEYWORDS:
        raise ValueError(f"지원하지 않는 시나리오입니다: {scenario} (중위/고위/저위 중 선택)")

    df, filename = _load_population_df(data_dir)
    year_cols = [c for c in df.columns if str(c).strip().isdigit()]

    median_prefix = SCENARIO_KEYWORDS["중위"]
    target_prefix = SCENARIO_KEYWORDS[scenario]

    med_15_64 = _extract_row_series(df, median_prefix, "인구(명): 15-64세", year_cols)
    med_65_plus = _extract_row_series(df, median_prefix, "인구(명): 65세 이상", year_cols)
    med_file_ratio = _extract_row_series(df, median_prefix, "노년부양비", year_cols)

    tgt_15_64 = _extract_row_series(df, target_prefix, "인구(명): 15-64세", year_cols)
    tgt_65_plus = _extract_row_series(df, target_prefix, "인구(명): 65세 이상", year_cols)
    tgt_file_ratio = _extract_row_series(df, target_prefix, "노년부양비", year_cols)

    filled_from_median_count = 0
    series = []

    for y_str in year_cols:
        year = int(y_str)
        pop_15_64 = tgt_15_64[y_str]
        pop_65_plus = tgt_65_plus[y_str]

        if pd.isna(pop_15_64) or pd.isna(pop_65_plus):
            pop_15_64 = med_15_64[y_str]
            pop_65_plus = med_65_plus[y_str]
            filled_from_median_count += 1

        pop_15_64_int = int(round(float(pop_15_64)))
        pop_65_plus_int = int(round(float(pop_65_plus)))

        old_age_dependency = round((pop_65_plus_int / pop_15_64_int) * 100.0, 2)
        workers_per_elderly = round(pop_15_64_int / pop_65_plus_int, 2)
        monthly_burden_won = round(config.ADEQUATE_LIVING_COST * (pop_65_plus_int / pop_15_64_int))
        monthly_burden_man_won = round(monthly_burden_won / 10000.0, 1)
        data_type = "실적" if year <= ACTUAL_END_YEAR else "추계"

        series.append(
            {
                "year": year,
                "data_type": data_type,
                "pop_15_64": pop_15_64_int,
                "pop_65_plus": pop_65_plus_int,
                "old_age_dependency_ratio": old_age_dependency,
                "workers_per_elderly": workers_per_elderly,
                "monthly_burden_per_youth": monthly_burden_won,
                "monthly_burden_man_won": monthly_burden_man_won,
            }
        )

    verification = verify_old_age_dependency(series, tgt_file_ratio, med_file_ratio)

    highlight = None
    highlight_note = None
    if birth_year is not None:
        target_year = int(birth_year) + config.PENSION_START_AGE
        matched = next((item for item in series if item["year"] == target_year), None)
        if matched is not None:
            highlight = dict(matched)
            highlight["birth_year"] = int(birth_year)
            highlight["target_age"] = config.PENSION_START_AGE
        else:
            highlight_note = (
                f"65세 도달 연도({target_year}년)가 통계 범위({series[0]['year']}~{series[-1]['year']}년)를 벗어났습니다."
            )

    logger.info(
        "[CALC] 인구 지표 계산 완료: scenario=%s, years=%d(%d~%d), 중위대체=%d개년, max_diff=%.4f",
        scenario,
        len(series),
        series[0]["year"],
        series[-1]["year"],
        filled_from_median_count,
        verification["max_diff"],
    )

    paygo_data = paygo_calc.calculate_paygo(
        birth_year=birth_year,
        monthly_salary=monthly_salary,
        data_dir=data_dir,
    )

    return {
        "scenario": scenario,
        "source_file": filename,
        "period": f"{series[0]['year']}~{series[-1]['year']}",
        "filled_from_median_years": filled_from_median_count,
        "verification": verification,
        "highlight": highlight,
        "highlight_note": highlight_note,
        "series": series,
        "paygo": paygo_data,
    }
