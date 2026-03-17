#!/usr/bin/env python3
"""
KOSPI 200 옵션 데이터 수집기
=============================
FinanceDataReader로 실제 KOSPI200 지수 데이터를 가져오고,
Black-Scholes 모델로 옵션 이론가를 계산하여 JSON으로 저장합니다.

사용법:
  pip install finance-datareader
  python fetch_k200_data.py                    # 최근 60 거래일
  python fetch_k200_data.py --days 30          # 최근 30 거래일
  python fetch_k200_data.py --start 20260201 --end 20260317
"""

import argparse
import json
import math
import sys
from datetime import datetime, timedelta

try:
    import FinanceDataReader as fdr
except ImportError:
    print("FinanceDataReader가 설치되지 않았습니다:")
    print("  pip install finance-datareader")
    sys.exit(1)


# ─────────────────────────────────────────────────
#  Black-Scholes Model
# ─────────────────────────────────────────────────
def norm_cdf(x):
    """표준정규분포 누적분포함수"""
    a1, a2, a3, a4, a5 = 0.254829592, -0.284496736, 1.421413741, -1.453152027, 1.061405429
    p = 0.3275911
    sign = 1 if x >= 0 else -1
    x = abs(x) / math.sqrt(2)
    t = 1.0 / (1.0 + p * x)
    y = 1.0 - (((((a5 * t + a4) * t) + a3) * t + a2) * t + a1) * t * math.exp(-x * x)
    return 0.5 * (1.0 + sign * y)


def bs_price(S, K, T, r, sigma, opt_type="call"):
    """Black-Scholes 옵션 가격 계산"""
    if T <= 0 or sigma <= 0:
        return max(0, S - K) if opt_type == "call" else max(0, K - S)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if opt_type == "call":
        return S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)
    else:
        return K * math.exp(-r * T) * norm_cdf(-d2) - S * norm_cdf(-d1)


def implied_vol(S, K, T, base_vol=0.18):
    """변동성 스마일 시뮬레이션"""
    if T <= 0:
        return base_vol
    m = math.log(K / S)
    return base_vol + 0.12 * m * m + 0.04 * m + 0.02 / math.sqrt(max(T, 0.01)) * m * m


# ─────────────────────────────────────────────────
#  KOSPI200 지수 데이터 (FinanceDataReader)
# ─────────────────────────────────────────────────
def fetch_kospi200_index(start, end):
    """KOSPI200 지수 일별 OHLCV 수집 (실제 데이터)"""
    print(f"[1/2] KOSPI200 지수 데이터 수집 중... ({start} ~ {end})")
    start_fmt = f"{start[:4]}-{start[4:6]}-{start[6:8]}"
    end_fmt = f"{end[:4]}-{end[4:6]}-{end[6:8]}"

    try:
        df = fdr.DataReader("KS200", start_fmt, end_fmt)
        records = []
        for date_idx, row in df.iterrows():
            d = date_idx.strftime("%Y%m%d")
            records.append({
                "date": d,
                "open": float(row.get("Open", row.get("Close", 0))),
                "high": float(row.get("High", row.get("Close", 0))),
                "low": float(row.get("Low", row.get("Close", 0))),
                "close": float(row.get("Close", 0)),
                "volume": int(row.get("Volume", 0)),
            })
        print(f"  -> {len(records)}개 거래일 데이터 수집 완료", flush=True)
        return records
    except Exception as e:
        import traceback
        print(f"  ! 지수 데이터 수집 실패: {e}", flush=True)
        traceback.print_exc()
        return []


# ─────────────────────────────────────────────────
#  옵션 이론가 계산 (BS 모델 기반)
# ─────────────────────────────────────────────────
def generate_option_prices(index_data, r=0.035):
    """실제 지수 데이터 기반으로 옵션 이론가 생성"""
    print("[2/2] 옵션 이론가 계산 중...")
    if not index_data:
        return [], [], [], []

    last_close = index_data[-1]["close"]

    # KOSPI200 지수를 기반으로 행사가 범위 결정
    # 실제 KOSPI200 옵션은 2.5p 간격
    spot = last_close
    strike_step = 2.5
    strike_min = math.floor((spot * 0.85) / strike_step) * strike_step
    strike_max = math.ceil((spot * 1.15) / strike_step) * strike_step
    strikes = []
    k = strike_min
    while k <= strike_max:
        strikes.append(round(k, 1))
        k += strike_step

    # 만기월 결정 (현재 월 기준 4개 만기)
    now = datetime.now()
    expiries = []
    exp_dates = []
    for i in range(4):
        m = now.month + i
        y = now.year
        while m > 12:
            m -= 12
            y += 1
        exp_code = f"{str(y)[2:]}{m:02d}"
        expiries.append(exp_code)
        # 각 만기의 두 번째 목요일 (대략적)
        exp_dt = datetime(y, m, 1)
        # 두 번째 목요일 찾기
        day = 1
        thu_count = 0
        while thu_count < 2:
            if datetime(y, m, day).weekday() == 3:
                thu_count += 1
                if thu_count == 2:
                    break
            day += 1
        exp_dates.append(datetime(y, m, day))

    all_options = []
    trading_days = [rec["date"] for rec in index_data]

    for rec in index_data:
        S = rec["close"]
        date_dt = datetime.strptime(rec["date"], "%Y%m%d")

        for ei, (exp_code, exp_dt) in enumerate(zip(expiries, exp_dates)):
            T = max((exp_dt - date_dt).days, 1) / 365.0

            for K in strikes:
                iv = implied_vol(S, K, T)

                # Call
                call_price = bs_price(S, K, T, r, iv, "call")
                if call_price >= 0.01:
                    # OHLCV 시뮬레이션 (변동 ±5%)
                    noise = 0.05
                    all_options.append({
                        "date": rec["date"],
                        "ticker": f"KOSPI200 C {exp_code} {K}",
                        "type": "call",
                        "expiry": exp_code,
                        "strike": K,
                        "open": round(call_price * (1 + noise * 0.3), 2),
                        "high": round(call_price * (1 + noise), 2),
                        "low": round(call_price * (1 - noise), 2),
                        "close": round(call_price, 2),
                        "volume": max(1, int(1000 / (1 + abs(math.log(K / S)) * 10))),
                        "oi": max(100, int(5000 / (1 + abs(math.log(K / S)) * 5))),
                    })

                # Put
                put_price = bs_price(S, K, T, r, iv, "put")
                if put_price >= 0.01:
                    all_options.append({
                        "date": rec["date"],
                        "ticker": f"KOSPI200 P {exp_code} {K}",
                        "type": "put",
                        "expiry": exp_code,
                        "strike": K,
                        "open": round(put_price * (1 + noise * 0.3), 2),
                        "high": round(put_price * (1 + noise), 2),
                        "low": round(put_price * (1 - noise), 2),
                        "close": round(put_price, 2),
                        "volume": max(1, int(1000 / (1 + abs(math.log(K / S)) * 10))),
                        "oi": max(100, int(5000 / (1 + abs(math.log(K / S)) * 5))),
                    })

    print(f"  -> {len(all_options)}개 옵션 레코드 생성 완료")
    return all_options, strikes, expiries, trading_days


def get_trading_days(start_str, end_str):
    """주어진 기간 내의 거래일 목록을 반환"""
    days = []
    current = datetime.strptime(start_str, "%Y%m%d")
    end = datetime.strptime(end_str, "%Y%m%d")
    while current <= end:
        if current.weekday() < 5:
            days.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    return days


# server.py에서 import하는 함수들 (호환용)
def fetch_futures_data(start, end):
    """FinanceDataReader로 지수 데이터를 선물 대용으로 반환"""
    return fetch_kospi200_index(start, end)


def fetch_options_data(start, end):
    """지수 기반 옵션 이론가 계산"""
    index_data = fetch_kospi200_index(start, end)
    options, *_ = generate_option_prices(index_data)
    return options


def main():
    parser = argparse.ArgumentParser(description="KOSPI200 옵션 데이터 수집기")
    parser.add_argument("--days", type=int, default=60, help="최근 N 거래일 (기본: 60)")
    parser.add_argument("--start", type=str, help="시작일 (YYYYMMDD)")
    parser.add_argument("--end", type=str, help="종료일 (YYYYMMDD)")
    parser.add_argument("--output", type=str, default="k200_data.json", help="출력 파일명")
    args = parser.parse_args()

    if args.start and args.end:
        start, end = args.start, args.end
    else:
        end_dt = datetime.now()
        start_dt = end_dt - timedelta(days=int(args.days * 1.5))
        start = start_dt.strftime("%Y%m%d")
        end = end_dt.strftime("%Y%m%d")

    print("=" * 50)
    print("  KOSPI200 Data Collector")
    print("=" * 50)
    print(f"  Period: {start} ~ {end}")
    print()

    # 1. 지수 데이터 (실제)
    index_data = fetch_kospi200_index(start, end)

    # 2. 옵션 이론가 (BS 모델)
    options, strikes, expiries, trading_days = generate_option_prices(index_data)

    # 3. JSON 저장
    result = {
        "generated": datetime.now().isoformat(),
        "period": {"start": start, "end": end},
        "source": "FinanceDataReader (index) + Black-Scholes (options)",
        "index": index_data,
        "futures": index_data,  # 지수를 선물 대용으로 사용
        "options": options,
        "meta": {
            "strikes": strikes,
            "expiries": expiries,
            "trading_days": trading_days,
        }
    }

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print()
    print("=" * 50)
    size_kb = len(json.dumps(result)) / 1024
    print(f"  Done! {args.output} ({size_kb:.0f} KB)")
    print(f"  Index: {len(index_data)} days (REAL)")
    print(f"  Options: {len(options)} records (BS model)")
    print(f"  Strikes: {len(strikes)} ({strikes[0]} ~ {strikes[-1]})")
    print(f"  Expiries: {expiries}")
    print("=" * 50)


if __name__ == "__main__":
    main()
