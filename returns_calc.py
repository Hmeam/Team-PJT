"""
자산별 장기 평균수익률(CAGR) 계산 모듈.
- 예금: data/deposit_rate*.xlsx (한국은행 ECOS 예금은행 수신금리, '저축성수신' 행)
- 채권: data/bond_10y*.csv (한국은행 ECOS 국고채 10년)
- 부동산: data/house_index*.xlsx (한국부동산원 주택 매매가격지수, 2005-12 대비 2025-12)
- 주식: FinanceDataReader KOSPI(KS11) 2005년 말 대비 2025년 말
원자료가 없거나 조회 실패 시 config.TEMP_ASSET_RETURNS 임시값으로 폴백한다.
"""

import glob
import logging
import os

import pandas as pd

import config

logger = logging.getLogger(__name__)

_RETURNS_CACHE: dict | None = None
_MDD_CACHE: dict | None = None


def _find_first_file(patterns: list[str]) -> str | None:
    """data 폴더에서 패턴과 일치하는 첫 번째 파일 경로를 반환한다."""
    for pattern in patterns:
        matches = sorted(glob.glob(pattern))
        if matches:
            return matches[0]
    return None


def _temp_entry(asset_key: str, reason: str) -> dict:
    """원자료가 없거나 오류 시 config.TEMP_ASSET_RETURNS 임시값을 반환한다."""
    temp = config.TEMP_ASSET_RETURNS[asset_key]
    return {
        "key": asset_key,
        "label": temp["label"],
        "cagr": temp["cagr"],
        "cagr_pct": round(temp["cagr"] * 100, 2),
        "period": f"{config.RETURN_START_YEAR}~{config.RETURN_END_YEAR} (임시값)",
        "used_rows": 0,
        "excluded_rows": 0,
        "excluded_reason": reason,
        "source": temp["source"],
        "is_temp": True,
    }


def _calc_compound_rate_cagr(rates_pct: list[float]) -> float:
    """연% 금리 목록으로부터 연평균 복리수익률(CAGR)을 계산한다."""
    growth = 1.0
    for r in rates_pct:
        growth *= 1.0 + (r / 100.0)
    return growth ** (1.0 / len(rates_pct)) - 1.0


def _calc_deposit_return(data_dir: str) -> dict:
    """예금: deposit_rate*.xlsx의 '저축성수신' 행에서 2006~2025년 CAGR을 계산한다."""
    path = _find_first_file([
        os.path.join(data_dir, "deposit_rate*.xlsx"),
        os.path.join(data_dir, "deposit_rate*.csv"),
    ])
    if not path:
        logger.warning("[DATA] 예금 원자료 없음 -> 임시값 사용")
        return _temp_entry("deposit", "data 폴더에 deposit_rate 파일이 없어 임시값 사용")

    try:
        df = pd.read_excel(path, sheet_name="데이터")
        total_rows = len(df)
        df["계정항목_clean"] = df["계정항목"].astype(str).str.strip()
        target = df[df["계정항목_clean"] == "저축성수신"]
        if target.empty:
            raise ValueError("'저축성수신' 행을 찾을 수 없습니다.")

        row = target.iloc[0]
        years = [str(y) for y in range(config.RETURN_START_YEAR, config.RETURN_END_YEAR + 1)]
        rates = [float(row[y]) for y in years if y in df.columns and pd.notna(row[y])]
        if len(rates) != len(years):
            raise ValueError(f"예금 연도 데이터 부족: {len(rates)}/{len(years)}")

        cagr = _calc_compound_rate_cagr(rates)
        excluded_rows = total_rows - 1
        logger.info(
            "[DATA] %s | 전체=%d행, 사용=1행(20개년 %d~%d), 제외=%d행, CAGR=%.2f%%",
            os.path.basename(path),
            total_rows,
            config.RETURN_START_YEAR,
            config.RETURN_END_YEAR,
            excluded_rows,
            cagr * 100,
        )
        return {
            "key": "deposit",
            "label": "예금",
            "cagr": round(cagr, 6),
            "cagr_pct": round(cagr * 100, 2),
            "period": f"{config.RETURN_START_YEAR}~{config.RETURN_END_YEAR} ({len(rates)}년)",
            "used_rows": len(rates),
            "excluded_rows": excluded_rows,
            "excluded_reason": "하위 세부 금리 항목(26행) 및 비교기간 외 2005년(1열) 제외",
            "source": "한국은행 ECOS 예금은행 수신금리(저축성수신)",
            "is_temp": False,
        }
    except Exception as exc:
        logger.exception("[ERROR] 예금 수익률 계산 실패: %s", exc)
        return _temp_entry("deposit", f"원자료 처리 오류로 임시값 사용 ({exc})")


def _calc_bond_return(data_dir: str) -> dict:
    """채권: bond_10y*.csv의 국고채(10년) 2006~2025년 CAGR을 계산한다."""
    path = _find_first_file([os.path.join(data_dir, "bond_10y*.csv")])
    if not path:
        logger.warning("[DATA] 채권 원자료 없음 -> 임시값 사용")
        return _temp_entry("bond", "data 폴더에 bond_10y CSV 파일이 없어 임시값 사용")

    df = None
    for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
        try:
            df = pd.read_csv(path, encoding=enc)
            break
        except Exception:
            continue

    if df is None or df.empty:
        return _temp_entry("bond", "bond_10y CSV 인코딩/읽기 실패로 임시값 사용")

    try:
        total_rows = len(df)
        row = df.iloc[0]
        years = [str(y) for y in range(config.RETURN_START_YEAR, config.RETURN_END_YEAR + 1)]
        rates = [float(row[y]) for y in years if y in df.columns and pd.notna(row[y])]
        if len(rates) != len(years):
            raise ValueError(f"채권 연도 데이터 부족: {len(rates)}/{len(years)}")

        cagr = _calc_compound_rate_cagr(rates)
        logger.info(
            "[DATA] %s | 전체=%d행, 사용=%d개년(%d~%d), 제외=0행(2005년 열 제외), CAGR=%.2f%%",
            os.path.basename(path),
            total_rows,
            len(rates),
            config.RETURN_START_YEAR,
            config.RETURN_END_YEAR,
            cagr * 100,
        )
        return {
            "key": "bond",
            "label": "채권",
            "cagr": round(cagr, 6),
            "cagr_pct": round(cagr * 100, 2),
            "period": f"{config.RETURN_START_YEAR}~{config.RETURN_END_YEAR} ({len(rates)}년)",
            "used_rows": len(rates),
            "excluded_rows": 0,
            "excluded_reason": "비교기간 외 2005년(1열)만 제외",
            "source": "한국은행 ECOS 시장금리(국고채 10년)",
            "is_temp": False,
        }
    except Exception as exc:
        logger.exception("[ERROR] 채권 수익률 계산 실패: %s", exc)
        return _temp_entry("bond", f"원자료 처리 오류로 임시값 사용 ({exc})")


def _calc_real_estate_return(data_dir: str) -> dict:
    """부동산: house_index*.xlsx의 2005-12 대비 2025-12 지수로 20년 CAGR을 계산한다."""
    path = _find_first_file([
        os.path.join(data_dir, "house_index*.xlsx"),
        os.path.join(data_dir, "house_index*.csv"),
    ])
    if not path:
        logger.warning("[DATA] 부동산 원자료 없음 -> 임시값 사용")
        return _temp_entry("real_estate", "data 폴더에 house_index 파일이 없어 임시값 사용")

    try:
        df = pd.read_excel(path, sheet_name=0)
        total_rows = len(df)
        df["시점_clean"] = df["시점"].astype(str).str.strip()

        start_ym = f"{config.RETURN_START_YEAR - 1}-12"  # 2005-12
        end_ym = f"{config.RETURN_END_YEAR}-12"          # 2025-12

        start_row = df[df["시점_clean"] == start_ym]
        end_row = df[df["시점_clean"] == end_ym]
        if start_row.empty or end_row.empty:
            raise ValueError(f"기준 시점({start_ym} 또는 {end_ym})을 찾을 수 없습니다.")

        start_idx = float(start_row["매매가격지수"].iloc[0])
        end_idx = float(end_row["매매가격지수"].iloc[0])
        n_years = config.RETURN_END_YEAR - (config.RETURN_START_YEAR - 1)  # 20년
        cagr = (end_idx / start_idx) ** (1.0 / n_years) - 1.0

        used_rows = len(df[(df["시점_clean"] >= start_ym) & (df["시점_clean"] <= end_ym)])
        excluded_rows = total_rows - used_rows
        logger.info(
            "[DATA] %s | 전체=%d행, 사용=%d행(%s~%s), 제외=%d행, CAGR=%.2f%%",
            os.path.basename(path),
            total_rows,
            used_rows,
            start_ym,
            end_ym,
            excluded_rows,
            cagr * 100,
        )
        return {
            "key": "real_estate",
            "label": "부동산",
            "cagr": round(cagr, 6),
            "cagr_pct": round(cagr * 100, 2),
            "period": f"{start_ym} ~ {end_ym} ({n_years}년)",
            "used_rows": used_rows,
            "excluded_rows": excluded_rows,
            "excluded_reason": "비교기간 외 2005-01~2005-11(11개월) 제외",
            "source": "한국부동산원 주택 매매가격지수",
            "is_temp": False,
        }
    except Exception as exc:
        logger.exception("[ERROR] 부동산 수익률 계산 실패: %s", exc)
        return _temp_entry("real_estate", f"원자료 처리 오류로 임시값 사용 ({exc})")


def _calc_stock_return(data_dir: str = config.DATA_DIR) -> dict:
    """주식: data/kospi.csv에서 KOSPI(KS11) 일별 종가를 읽어 20년 CAGR을 계산한다."""
    try:
        start_year_prev = config.RETURN_START_YEAR - 1  # 2005
        end_year = config.RETURN_END_YEAR              # 2025
        kospi_path = os.path.join(data_dir, "kospi.csv")

        if not os.path.exists(kospi_path):
            raise FileNotFoundError(f"{kospi_path} 파일이 없습니다.")

        df = pd.read_csv(kospi_path, encoding="utf-8-sig", parse_dates=["Date"], index_col="Date")
        source_label = "data/kospi.csv (KOSPI 지수, 배당 제외 가격수익률)"
        data_origin = os.path.basename(kospi_path)

        if df is None or df.empty:
            raise ValueError("KOSPI 데이터가 비어 있습니다.")

        df = df.sort_index()
        total_rows = len(df)
        df_start = df.loc[str(start_year_prev)]
        df_end = df.loc[str(end_year)]
        if df_start.empty or df_end.empty:
            raise ValueError("기준연도(2005 또는 2025) 거래일 데이터가 없습니다.")

        start_close = float(df_start["Close"].iloc[-1])
        end_close = float(df_end["Close"].iloc[-1])
        n_years = end_year - start_year_prev  # 20년
        cagr = (end_close / start_close) ** (1.0 / n_years) - 1.0

        start_date = str(df_start.index[-1].date())
        end_date = str(df_end.index[-1].date())
        logger.info(
            "[DATA] %s | 전체=%d거래일, 기준=%s(%.2f)~%s(%.2f), CAGR=%.2f%%",
            data_origin,
            total_rows,
            start_date,
            start_close,
            end_date,
            end_close,
            cagr * 100,
        )
        return {
            "key": "stock",
            "label": "주식",
            "cagr": round(cagr, 6),
            "cagr_pct": round(cagr * 100, 2),
            "period": f"{start_date} ~ {end_date} ({n_years}년)",
            "used_rows": total_rows,
            "excluded_rows": 0,
            "excluded_reason": "없음 (전체 거래일 중 연말 종가 기준)",
            "source": source_label,
            "is_temp": False,
        }
    except Exception as exc:
        logger.exception("[ERROR] 주식(KOSPI) 수익률 조회 실패 -> 임시값 사용: %s", exc)
        return _temp_entry("stock", f"KOSPI 데이터 조회 실패로 임시값 사용 ({exc})")


def _parse_ym_or_ymd(date_str: str) -> tuple[int, int]:
    """'YYYY-MM-DD' 또는 'YYYY-MM' 문자열에서 (연, 월)을 추출한다."""
    parts = date_str.split("-")
    return int(parts[0]), int(parts[1])


def _compute_mdd(dates: list[str], values: list[float]) -> dict:
    """날짜/가격 시계열로부터 MDD, 최고점/최저점 날짜·가격, 회복 기간(개월), 낙폭 시계열을 계산한다."""
    if not dates or len(dates) != len(values):
        return {
            "mdd_pct": None,
            "peak_date": None,
            "peak_value": None,
            "trough_date": None,
            "trough_value": None,
            "recovery_date": None,
            "recovery_months": "데이터 없음",
            "drawdown_series": [],
        }

    running_peak = values[0]
    running_peak_idx = 0

    mdd = 0.0
    mdd_peak_idx = 0
    mdd_trough_idx = 0

    drawdown_series = []
    for i, val in enumerate(values):
        if val >= running_peak:
            running_peak = val
            running_peak_idx = i
        dd = (val - running_peak) / running_peak if running_peak > 0 else 0.0
        drawdown_series.append({"date": dates[i], "drawdown_pct": round(dd * 100, 2)})

        if dd < mdd:
            mdd = dd
            mdd_peak_idx = running_peak_idx
            mdd_trough_idx = i

    peak_val = values[mdd_peak_idx]
    trough_val = values[mdd_trough_idx]
    peak_date = dates[mdd_peak_idx]
    trough_date = dates[mdd_trough_idx]

    # 회복 시점 탐색: 최저점 이후 최초로 최고점(peak_val) 이상 회복한 날
    recovery_idx = None
    for j in range(mdd_trough_idx + 1, len(values)):
        if values[j] >= peak_val:
            recovery_idx = j
            break

    if recovery_idx is not None:
        recovery_date = dates[recovery_idx]
        py, pm = _parse_ym_or_ymd(peak_date)
        ry, rm = _parse_ym_or_ymd(recovery_date)
        recovery_months = (ry - py) * 12 + (rm - pm)
    else:
        recovery_date = None
        recovery_months = "미회복"

    return {
        "mdd_pct": round(mdd * 100, 2),
        "peak_date": peak_date,
        "peak_value": round(peak_val, 2),
        "trough_date": trough_date,
        "trough_value": round(trough_val, 2),
        "recovery_date": recovery_date,
        "recovery_months": recovery_months,
        "drawdown_series": drawdown_series,
    }


def _calc_stock_mdd(data_dir: str = config.DATA_DIR) -> dict:
    """주식(KOSPI) 2006~2025 일별 종가 기준 MDD 및 낙폭 시계열을 계산한다."""
    kospi_path = os.path.join(data_dir, "kospi.csv")
    if not os.path.exists(kospi_path):
        return {
            "key": "stock",
            "label": "주식",
            "mdd_pct": None,
            "note": "data/kospi.csv가 없어 MDD를 계산하지 못했습니다.",
            "drawdown_series": [],
        }

    df = pd.read_csv(kospi_path, encoding="utf-8-sig", parse_dates=["Date"], index_col="Date").sort_index()
    df_period = df.loc[f"{config.RETURN_START_YEAR}-01-01":f"{config.RETURN_END_YEAR}-12-31"]
    dates = [str(d.date()) for d in df_period.index]
    values = [float(v) for v in df_period["Close"]]

    mdd_info = _compute_mdd(dates, values)
    mdd_info.update({
        "key": "stock",
        "label": "주식",
        "period": f"{config.RETURN_START_YEAR}~{config.RETURN_END_YEAR} (일별 종가)",
        "note": "KOSPI 일별 종가 기준 최대 낙폭",
    })
    logger.info(
        "[DATA] 주식 MDD | MDD=%.2f%%, 고점=%s(%.2f), 저점=%s(%.2f), 회복=%s개월",
        mdd_info["mdd_pct"],
        mdd_info["peak_date"],
        mdd_info["peak_value"],
        mdd_info["trough_date"],
        mdd_info["trough_value"],
        mdd_info["recovery_months"],
    )
    return mdd_info


def _calc_real_estate_mdd(data_dir: str = "data") -> dict:
    """부동산(주택 매매가격지수) 2006~2025 월별 지수 기준 MDD 및 낙폭 시계열을 계산한다."""
    path = _find_first_file([
        os.path.join(data_dir, "house_index*.xlsx"),
        os.path.join(data_dir, "house_index*.csv"),
    ])
    if not path:
        return {
            "key": "real_estate",
            "label": "부동산",
            "mdd_pct": None,
            "note": "house_index 파일이 없어 MDD를 계산하지 못했습니다.",
            "drawdown_series": [],
        }

    df = pd.read_excel(path, sheet_name=0)
    df["시점_clean"] = df["시점"].astype(str).str.strip()
    start_ym = f"{config.RETURN_START_YEAR}-01"
    end_ym = f"{config.RETURN_END_YEAR}-12"
    df_period = df[(df["시점_clean"] >= start_ym) & (df["시점_clean"] <= end_ym)].sort_values("시점_clean")

    dates = df_period["시점_clean"].tolist()
    values = [float(v) for v in df_period["매매가격지수"]]

    mdd_info = _compute_mdd(dates, values)
    mdd_info.update({
        "key": "real_estate",
        "label": "부동산",
        "period": f"{start_ym}~{end_ym} (월별 지수)",
        "note": "한국부동산원 주택 매매가격지수 기준 최대 낙폭",
    })
    logger.info(
        "[DATA] 부동산 MDD | MDD=%.2f%%, 고점=%s(%.2f), 저점=%s(%.2f), 회복=%s",
        mdd_info["mdd_pct"],
        mdd_info["peak_date"],
        mdd_info["peak_value"],
        mdd_info["trough_date"],
        mdd_info["trough_value"],
        mdd_info["recovery_months"],
    )
    return mdd_info


def get_asset_mdd(data_dir: str = config.DATA_DIR) -> dict:
    """4대 자산의 2006~2025년 MDD 및 낙폭 시계열을 반환한다."""
    global _MDD_CACHE
    if _MDD_CACHE is not None and data_dir == config.DATA_DIR:
        return _MDD_CACHE

    result = {
        # 원금 손실 없음(예금자보호 한도 내)
        "deposit": {
            "key": "deposit",
            "label": "예금",
            "mdd_pct": 0.0,
            "peak_date": None,
            "peak_value": None,
            "trough_date": None,
            "trough_value": None,
            "recovery_date": None,
            "recovery_months": 0,
            "note": "원금 손실 없음(예금자보호 한도 내)",
            "drawdown_series": [],
        },
        "bond": {
            "key": "bond",
            "label": "채권",
            "mdd_pct": None,
            "peak_date": None,
            "peak_value": None,
            "trough_date": None,
            "trough_value": None,
            "recovery_date": None,
            "recovery_months": None,
            "note": "금리 데이터라 채권 가격 낙폭을 직접 계산할 수 없어 MDD를 산출하지 않음",
            "drawdown_series": [],
        },
        "stock": _calc_stock_mdd(data_dir),
        "real_estate": _calc_real_estate_mdd(data_dir),
    }
    if data_dir == config.DATA_DIR:
        _MDD_CACHE = result
    return result


def get_asset_returns(data_dir: str = config.DATA_DIR, force_refresh: bool = False) -> dict:
    """4대 자산(예금, 채권, 주식, 부동산)의 장기 연평균 복리수익률(CAGR)과 MDD를 반환한다."""
    global _RETURNS_CACHE
    if _RETURNS_CACHE is not None and not force_refresh and data_dir == config.DATA_DIR:
        return _RETURNS_CACHE

    assets = {
        "deposit": _calc_deposit_return(data_dir),
        "bond": _calc_bond_return(data_dir),
        "stock": _calc_stock_return(data_dir),
        "real_estate": _calc_real_estate_return(data_dir),
    }
    mdd = get_asset_mdd(data_dir)

    has_temp = any(v["is_temp"] for v in assets.values())
    cautions = []
    if has_temp:
        temp_names = [v["label"] for v in assets.values() if v["is_temp"]]
        cautions.append(
            f"원자료 미제공 또는 조회 실패로 임시값이 사용된 자산이 있습니다: {', '.join(temp_names)} (임시값 표시)"
        )

    result = {
        "period": f"{config.RETURN_START_YEAR}~{config.RETURN_END_YEAR} (20년)",
        "has_temp": has_temp,
        "assets": assets,
        "mdd": mdd,
        "cautions": cautions,
    }
    if data_dir == config.DATA_DIR:
        _RETURNS_CACHE = result
    return result
