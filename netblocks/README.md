# µBench の NetBlocks 対応

µBench のサービス間通信（REST）を、NetBlocks で生成したプロトコル（udp-oe）に置き換える。
利用者 → s0 の入口と `/metrics` は HTTP のまま。置き換えるのはサービス間だけ。

```text
利用者 ─HTTP→ s0 ─NetBlocks（net1、Ethernet 直、IP なし）→ s1 → s2 …
               └─ eth0（Kubernetes の普通のネットワーク）: 入口の HTTP、/metrics、kubectl exec
```

更新：2026-12-12（段階C まで完了。名前の解決の見直し（段階1）に入る前）

## ファイル

| ファイル | 役割 |
|---|---|
| `nb.py` | NetBlocks（libnb.so）を Python から使う包み。`call`（呼ぶ）と `start_serving`（呼ばれる） |
| `runtime/` | libnb.so の C の部分。`linux_runtime.c`（Raw Socket で送受信）、`routing.c`（ID → MAC の表） |
| `schedules/` | プロトコルの設定（`udp-oe.cpp`、`common.h`）。ping-pong からの写し（PLDI アーティファクトが元、MIT） |
| `Makefile` | `make` で `build/libnb.so` を作る（BuildIt → NetBlocks → 生成 → libnb.so） |
| `Dockerfile` | NetBlocks 版のイメージ（`mubench-nb:v3`）。REST 版も同じイメージを使う |
| `k8s_gen.py` | サービス一覧から Kubernetes の YAML を作る（NetBlocks 版・REST 版） |
| `check_exp.sh` | 測る前の確認（net1 の MAC と、トレース1件の応答） |
| `run_exp.sh` | 1つの実験を測る（NetBlocks 版 → REST 版を片方ずつ） |
| `measure.py` | E2E の時間を測る（並行数1）。s0 の `/metrics` から内訳も出す |
| `docker-test/` | Docker で試すときの workmodel（2台・3台） |
| `nb_test*.py`、`libnb_test.py` | 初期の確認用スクリプト（段階1〜3）。今は使っていない |

µBench 本体で変えたのは `ServiceCell/CellController-mp.py`（`request_method == "netblocks"` の分岐と `handle`）と
`ServiceCell/ExternalServiceExecutor.py`（`request_NetBlocks`）、`CustomFunctions/FixedLoader.py`（新規）。

net-blocks（submodule、自分の fork）は `feature/mubench` ブランチを使う。変更は1つだけ：
接続のない相手から届いたフレームで `abort()` せず、捨てるようにした（identifier_module.cpp）。

## 仕組み

**メッセージ**（nb.py）

| 向き | 中身 |
|---|---|
| 要求 | `b"Q"` ＋ 中身（トレースの部分木の JSON、トレースなしならサービス名） |
| 返事 | `b"R"` ＋ 状態1バイト（`b"1"` 成功 / `b"0"` 失敗）＋ 本文 |

- 中身は最大 1001 B（1フレーム 1024 − ヘッダ 22 − 印 1）。超えると送らずにエラーにする。応答は `fixed_loader`（500 B 固定）。
- 受信は「待っているスレッド自身」が進める（`call` は返事待ちの間、serve のスレッドは要求がない間）。
  届いたものは印で振り分けるので、呼ばれている途中で、さらに下流を `call` できる（深さ2以上）。
  受信専用のスレッドを置く形は、スレッドの受け渡しで1往復が約10倍遅くなったのでやめた。
- `call` はロックで同時に1つ（返事に番号がないため）。時間切れは 30 秒（gunicorn と同じ）。
- 呼ばれる側（`NB_SERVE=1`）は busy-poll（待っている間も CPU を1つ使う）。

**宛先**（今：規則で決める）

- サービス名 `sN` → ID `0xC0000201 + N` → MAC `02:00` ＋ ID の4バイト（nb.py の `service_id` / `service_mac`）。
- 各 Pod の net1 の MAC は、NAD の `tuning` で同じ規則の値に固定する（k8s_gen.py が作る）。
- 各 Pod は起動時に workmodel の全サービスと接続しておく（接続表にない相手からのフレームは捨てられるため）。
- **見直し予定**：Headless Service で Pod の IP を引き、MAC を IP から計算する形に変える（下の「今後」）。

## 作り方

```bash
make -C netblocks                                              # libnb.so（初回は数分）
docker build -t mubench-rest:phase03-metrics-v1 ServiceCell    # 土台（µBench 本体）
docker build -f netblocks/Dockerfile -t mubench-nb:v3 .
docker save mubench-nb:v3 | sudo microk8s ctr image import -
```

g++ 15（Ubuntu 26.04 など）でも通るよう、Makefile で `-include cstdint` を付けている（BuildIt 側の不備）。

## 動かし方・測り方（muBench/ で実行）

前提：MicroK8s に dns・multus を入れておく。macvlan の親にする IF（例：仮想 IF `nb0`）を用意する。

```bash
sudo ip link add nb0 type dummy && sudo ip link set nb0 up     # 再起動すると消える

T=Examples/Alibaba/traces-mbench/seq                           # 先に traces-mbench.zip を展開しておく
python3 netblocks/k8s_gen.py $T/app16/service_graph.json exp1 --node <ノード名> --master nb0 \
    --traces $T/app16/trace00640.json                          # 使うサービスだけの YAML とトレースのコピー
bash netblocks/check_exp.sh exp1 <ノードの IP>                  # MAC と応答の確認
bash netblocks/run_exp.sh exp1 <ノードの IP> 200 ../results/mubench/<日付>        # まとめて測る
bash netblocks/run_exp.sh exp3 <ノードの IP> 200 ../results/mubench/<日付> each   # 1本ずつ測る
```

論文用の3つの実験（自分を呼ぶ部分のないトレース）：

| 実験 | トレース | 形 |
|---|---|---|
| exp1 | app16/trace00640 | s0 → s9（1回の呼び出し） |
| exp2 | app8/trace00001 | s0 → s10 → s3（使えるトレースで一番多い形、1029件） |
| exp3 | app18 の 00004, 00007, 00031, 00008, 00153, 00001, 00289 | s0 → {s29, s8 → s4 ×1〜7}（呼び出し3〜9回） |

## 分かったこと（この PC：WSL2、4 CPU での値）

- exp1（s0 → s9、200件）の内訳（平均）：

  | | NetBlocks | REST |
  |---|---|---|
  | E2E | 7.8 ms | 9.9 ms |
  | s0 が s9 を呼ぶ時間（external） | 2.5 ms | 6.3 ms |
  | 利用者 ↔ s0 の HTTP | 4.2 ms | 2.8 ms |

  NetBlocks の通信そのものは約 30 µs。external の残りと E2E の大半は、µBench の Python の処理
  （要求ごとのスレッド作成、ログ、JSON など）。入口は REST 版が gunicorn、NetBlocks 版が Flask の開発用サーバ。
- busy-poll のため、呼ばれる側のサービスの数が CPU コアの数を超えると、NetBlocks 版が大きく遅くなる
  （app9 の最大トレースで REST 430 ms に対し NetBlocks 2167 ms）。測定用のマシンはコアに余裕を持たせる。
- Alibaba のトレース（seq 11,451件）の 56% は、サービスが自分自身を呼ぶ。今の設定（1プロセス・1スレッド）では
  REST 版も NetBlocks 版も動かないので除いている。自分を呼ばないトレースの深さは最大2。

## 制約と今後

| 項目 | 内容 |
|---|---|
| 名前の解決（次にやる） | 段階1：Headless Service → Pod の IP（＝ NetBlocks の ID）→ MAC ＝ `02:00` ＋ IP の4バイト。各 Pod の net1 の MAC は initContainer が自分の IP から設定する。段階2：その処理を、macvlan の後に連結する自作の CNI プラグイン（tuning のようなもの）に移す |
| 自分を呼ぶトレース | 自分宛ての接続、`call` の待ち中に要求を処理、要求に番号を付ける（`MAX_PAYLOAD` は 999 B になる）。REST 版はスレッド数（`TN`）を増やす |
| busy-poll | 待つときは眠る版（`poll()`）を別ブランチで作って比べる |
| par（同時の呼び出し） | 今は `call` のロックで順番になる。要求に番号を付ければ同時にできる |
| 大きいメッセージ | 1001 B を超えるトレースは使えない（par の最大トレースなど） |
