"""
E2E の時間を測る（並行数1）。s0 にトレースを1件ずつ送り、応答までの時間を記録する。

使い方（muBench/ で実行）:
  python3 netblocks/measure.py <入口のURL> <トレースのフォルダ> <繰り返し回数> <出力のCSV>
  例: python3 netblocks/measure.py http://172.31.21.3:31120/api/v1 \
          Examples/Alibaba/traces-mbench/seq/app29 100 ../results/mubench/20261212/nb-app29.csv

自分を呼ぶ部分のあるトレースは除く（今は NetBlocks 版も REST 版も対応していないため）。
NetBlocks 版と REST 版は、同じ引数で片方ずつ測ること（送る順番も同じになる）。

E2E のほかに、s0 の /metrics を本番の前後で読み、1件あたりの内訳（平均）も出す:
  request  … s0 が要求を受けてから返すまで（= internal + external + その他）
  internal … s0 の内部処理
  external … s0 が下流を呼ぶ時間（下流の処理も含む）← 通信方式の違いが出るところ
  E2E - request … 利用者 ↔ s0 の HTTP（入口）の分
内訳は <出力のCSV> の拡張子を -breakdown.json に変えたファイルにも書く。
"""
import csv
import glob
import json
import os
import re
import sys
import time

import requests

WARMUP = 10  # 最初に送って捨てる件数（接続の準備などの影響を除く）

# s0 の /metrics から読む値（µBench の CellController-mp.py の Summary の名前）
METRICS = {"request": "mub_request_processing_latency_milliseconds",
           "internal": "mub_internal_processing_latency_milliseconds",
           "external": "mub_external_processing_latency_milliseconds"}


def has_self(node, parent):
    """呼び出しの木の中で、親と子の名前が同じ（自分を呼ぶ）ところがあれば True。"""
    return any(k.split("__")[0] == parent or has_self(v, k.split("__")[0])
               for group in node for k, v in group.items())


def load_traces(folder):
    """フォルダの trace*.json を読み、自分を呼ぶ部分のないものだけを [(ファイル名, 中身)] で返す。"""
    traces = []
    for path in sorted(glob.glob(os.path.join(folder, "trace*.json"))):
        trace = json.load(open(path))
        root = list(trace)[0]                       # "s0__12345"
        if not has_self(trace[root], root.split("__")[0]):
            traces.append((os.path.basename(path), trace))
    return traces


def read_metrics(session, metrics_url):
    """s0 の /metrics から、各値の (_sum の合計, _count の合計) を {名前: (sum, count)} で返す。
    ラベル（method や endpoint）ごとに行が分かれているので、全部足す。"""
    text = session.get(metrics_url).text
    result = {}
    for key, name in METRICS.items():
        sums = re.findall(rf"^{name}_sum{{.*}} (\S+)$", text, re.M)
        counts = re.findall(rf"^{name}_count{{.*}} (\S+)$", text, re.M)
        result[key] = (sum(map(float, sums)), sum(map(float, counts)))
    return result


def main():
    url, folder, repeat, out_csv = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]

    # 1・2. 送る順番：「全トレースを1周」を repeat 回
    traces = load_traces(folder)
    order = traces * repeat
    print(f"{len(traces)} traces x {repeat} = {len(order)} requests -> {url}")

    session = requests.Session()  # s0 との TCP 接続を使い回す
    metrics_url = url.split("/api/")[0] + "/metrics"   # http://IP:port/api/v1 → http://IP:port/metrics

    # 3. 慣らし（結果は捨てる）
    for name, trace in order[:WARMUP]:
        session.post(url, json=trace)

    # 4. 本番：1件ずつ送って時間を測る（前後で /metrics を読む。慣らしの分は差に入らない）
    before = read_metrics(session, metrics_url)
    rows = []
    for name, trace in order:
        start = time.perf_counter()
        response = session.post(url, json=trace)
        ms = (time.perf_counter() - start) * 1000
        rows.append((name, response.status_code, ms))
    after = read_metrics(session, metrics_url)

    # 5. CSV に書き出す（1行に1件）
    os.makedirs(os.path.dirname(out_csv) or ".", exist_ok=True)
    with open(out_csv, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["trace", "status", "ms"])
        writer.writerows(rows)

    # まとめを表示する
    times = sorted(ms for _, _, ms in rows)
    errors = sum(1 for _, status, _ in rows if status != 200)
    print(f"done: {len(rows)} requests, non-200 {errors}")
    print(f"p50 {times[len(times) // 2]:.2f} ms  p99 {times[int(len(times) * 0.99)]:.2f} ms"
          f"  mean {sum(times) / len(times):.2f} ms")
    print(f"wrote {out_csv}")

    # 内訳（1件あたりの平均）＝ 本番の前後の差の sum ÷ 差の count
    breakdown = {key: (after[key][0] - before[key][0]) / (after[key][1] - before[key][1]) for key in METRICS}
    breakdown["e2e"] = sum(times) / len(times)
    breakdown["entry_http"] = breakdown["e2e"] - breakdown["request"]
    print("breakdown (mean ms): " + "  ".join(f"{k} {v:.2f}" for k, v in breakdown.items()))
    out_json = os.path.splitext(out_csv)[0] + "-breakdown.json"
    json.dump(breakdown, open(out_json, "w"), indent=2)
    print(f"wrote {out_json}")


if __name__ == "__main__":
    main()
