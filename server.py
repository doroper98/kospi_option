#!/usr/bin/env python3
"""
KOSPI 200 옵션 데이터 서버
===========================
Flask 기반 서버. 브라우저에서 버튼 클릭으로 pykrx 실데이터 수집.
LAN/외부 접속 지원.

사용법:
  pip install flask pykrx
  python server.py                  # LAN 접속 (같은 Wi-Fi)
  python server.py --public         # 외부 접속 (ngrok)
  python server.py --port 8080      # 포트 변경
"""

import argparse
import json
import os
import socket
import sys
import threading
from datetime import datetime, timedelta

from flask import Flask, jsonify, request, send_from_directory

# 같은 폴더의 fetch_k200_data.py에서 함수 import
from fetch_k200_data import fetch_kospi200_index, generate_option_prices, get_trading_days

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARCHIVE_DIR = os.path.join(BASE_DIR, "data_archive")

app = Flask(__name__, static_folder=BASE_DIR, static_url_path="/static")

# 수집 상태 추적
fetch_status = {"running": False, "progress": "", "error": None}


# ─────────────────────────────────────────────────
#  Static file serving
# ─────────────────────────────────────────────────
@app.route("/")
def index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/<path:filename>")
def static_files(filename):
    return send_from_directory(BASE_DIR, filename)


# ─────────────────────────────────────────────────
#  API: Fetch real data from KRX
# ─────────────────────────────────────────────────
@app.route("/api/fetch-data", methods=["POST"])
def api_fetch_data():
    global fetch_status

    if fetch_status["running"]:
        return jsonify({"error": "이미 데이터 수집 중입니다. 잠시 후 다시 시도하세요."}), 409

    body = request.get_json(silent=True) or {}
    days = body.get("days", 60)
    start = body.get("start")
    end = body.get("end")

    if start and end:
        pass  # use provided dates
    else:
        end_dt = datetime.now()
        start_dt = end_dt - timedelta(days=int(days * 1.5))  # 주말 감안
        start = start_dt.strftime("%Y%m%d")
        end = end_dt.strftime("%Y%m%d")

    fetch_status = {"running": True, "progress": "수집 시작...", "error": None}

    try:
        # 1. 지수 데이터 (실제 - FinanceDataReader)
        fetch_status["progress"] = "[1/2] KOSPI200 지수 데이터 수집 중..."
        with open(os.path.join(BASE_DIR, "server_debug.log"), "a", encoding="utf-8") as log:
            log.write(f"\n[{datetime.now()}] Fetching index: {start} ~ {end}\n")
        index_data = fetch_kospi200_index(start, end)
        futures = index_data  # 지수를 선물 대용으로 사용
        with open(os.path.join(BASE_DIR, "server_debug.log"), "a", encoding="utf-8") as log:
            log.write(f"[{datetime.now()}] Index records: {len(index_data)}\n")

        # 2. 옵션 이론가 계산 (BS 모델)
        fetch_status["progress"] = "[2/2] 옵션 이론가 계산 중..."
        options, strikes, expiries, trading_days = generate_option_prices(index_data)
        print(f"[API] Options: {len(options)}, Strikes: {len(strikes)}, Expiries: {expiries}")

        # 3. JSON 결과 생성
        result = {
            "generated": datetime.now().isoformat(),
            "period": {"start": start, "end": end},
            "source": "FinanceDataReader (index) + Black-Scholes (options)",
            "index": index_data,
            "futures": futures,
            "options": options,
            "meta": {
                "strikes": strikes,
                "expiries": expiries,
                "trading_days": trading_days,
            }
        }

        # 5. k200_data.json 저장 (최신)
        main_path = os.path.join(BASE_DIR, "k200_data.json")
        with open(main_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        # 6. 아카이브 저장
        os.makedirs(ARCHIVE_DIR, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        archive_path = os.path.join(ARCHIVE_DIR, f"{ts}.json")
        with open(archive_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        fetch_status = {"running": False, "progress": "완료", "error": None}

        return jsonify({
            "success": True,
            "message": f"선물 {len(futures)}건, 옵션 {len(options)}건, 지수 {len(index_data)}건 수집 완료",
            "archive": f"{ts}.json",
            "data": result
        })

    except Exception as e:
        import traceback
        fetch_status = {"running": False, "progress": "", "error": str(e)}
        with open(os.path.join(BASE_DIR, "server_debug.log"), "a", encoding="utf-8") as log:
            log.write(f"[{datetime.now()}] ERROR: {e}\n")
            traceback.print_exc(file=log)
        return jsonify({"error": f"데이터 수집 실패: {str(e)}"}), 500


# ─────────────────────────────────────────────────
#  API: Fetch status (for polling during long fetch)
# ─────────────────────────────────────────────────
@app.route("/api/fetch-status")
def api_fetch_status():
    return jsonify(fetch_status)


@app.route("/api/debug-test")
def api_debug_test():
    """디버그용: FinanceDataReader 직접 테스트"""
    try:
        import FinanceDataReader as fdr
        df = fdr.DataReader("KS200", "2026-03-10", "2026-03-17")
        records = []
        for date_idx, row in df.iterrows():
            records.append({
                "date": date_idx.strftime("%Y%m%d"),
                "close": float(row.get("Close", 0)),
            })
        return jsonify({"ok": True, "records": len(records), "data": records})
    except Exception as e:
        import traceback
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()})


# ─────────────────────────────────────────────────
#  API: Archive management
# ─────────────────────────────────────────────────
@app.route("/api/list-archive")
def api_list_archive():
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    files = sorted(
        [f for f in os.listdir(ARCHIVE_DIR) if f.endswith(".json")],
        reverse=True
    )
    archive_list = []
    for f in files:
        path = os.path.join(ARCHIVE_DIR, f)
        size_kb = os.path.getsize(path) / 1024
        archive_list.append({"filename": f, "size_kb": round(size_kb, 1)})
    return jsonify(archive_list)


@app.route("/api/load-archive/<filename>")
def api_load_archive(filename):
    # 경로 탈출 방지
    if ".." in filename or "/" in filename or "\\" in filename:
        return jsonify({"error": "잘못된 파일명"}), 400
    filepath = os.path.join(ARCHIVE_DIR, filename)
    if not os.path.exists(filepath):
        return jsonify({"error": "파일을 찾을 수 없습니다"}), 404
    return send_from_directory(ARCHIVE_DIR, filename)


# ─────────────────────────────────────────────────
#  Utilities
# ─────────────────────────────────────────────────
def get_lan_ip():
    """LAN IP 주소 자동 감지"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def print_banner(port, lan_ip, public_url=None):
    """서버 시작 시 배너 출력"""
    import io, sys
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    print()
    print("=" * 50)
    print("  KOSPI 200 Option Data Server")
    print("=" * 50)
    print(f"  Local:   http://localhost:{port}")
    print(f"  LAN:     http://{lan_ip}:{port}")
    if public_url:
        print(f"  Public:  {public_url}")
    print()
    print(f"  Phone:   http://{lan_ip}:{port}")
    print("-" * 50)
    print("  Ctrl+C to stop")
    print("=" * 50)
    print()


def start_ngrok(port):
    """ngrok 터널 시작"""
    try:
        from pyngrok import ngrok
        tunnel = ngrok.connect(port)
        return tunnel.public_url
    except ImportError:
        print("  [!] pyngrok가 설치되지 않았습니다.")
        print("      pip install pyngrok")
        print("      ngrok 없이 LAN 모드로 실행합니다.")
        return None
    except Exception as e:
        print(f"  [!] ngrok 연결 실패: {e}")
        return None


# ─────────────────────────────────────────────────
#  Main
# ─────────────────────────────────────────────────
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="KOSPI200 옵션 데이터 서버")
    parser.add_argument("--port", type=int, default=5000, help="서버 포트 (기본: 5000)")
    parser.add_argument("--public", action="store_true", help="ngrok으로 외부 접속 활성화")
    args = parser.parse_args()

    lan_ip = get_lan_ip()
    public_url = None

    if args.public:
        public_url = start_ngrok(args.port)

    print_banner(args.port, lan_ip, public_url)

    app.run(host="0.0.0.0", port=args.port, debug=False)
