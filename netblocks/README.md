# µBench の NetBlocks 対応

µBench のサービス間通信を、NetBlocks で生成したプロトコル（RPC モジュール入りの `rpc-oe`）に置き換える。
利用者 → s0 の入口と `/metrics` は HTTP のまま。置き換えるのはサービス間だけ。
比べる相手として、REST 版と gRPC 版も同じ条件で動かせる。

```text
利用者 ─HTTP→ s0 ─NetBlocks-RPC（net1、Ethernet 直、IP なし）→ s1 → s2 …
               └─ eth0（Kubernetes の普通のネットワーク）: 入口の HTTP、/metrics、kubectl exec
```

更新：2026-12-17（ブランチ `feature/nb-mac-only`、イメージ `mubench-nb:v7`。v6 との違いはヘッダから ID 8 B を除いたことだけ）

## ファイル

| ファイル | 役割 |
|---|---|
| `nb.py` | NetBlocks（libnb.so）を Python から使う包み。`call`（呼ぶ）と `start_serving`（呼ばれる） |
| `set_mac.py` | initContainer で動く。自分の Pod の IP から MAC を計算し、net1 に付ける |
| `runtime/` | libnb.so の C の部分。`linux_runtime.c`（Raw Socket で送受信） |
| `schedules/` | プロトコルの設定。`rpc-oe.cpp`（今使うもの）、`udp-oe.cpp`（前の版）、`common.h`。PLDI アーティファクトが元（MIT） |
| `Makefile` | `make` で `build/libnb.so` を作る（BuildIt → NetBlocks → 生成 → libnb.so）。既定は `rpc-oe` |
| `Dockerfile` | イメージ（`mubench-nb:v7`）。NetBlocks 版・REST 版・gRPC 版とも、このイメージを使う |
| `k8s_gen.py` | サービス一覧から Kubernetes の YAML を作る（`nb.yaml`、`rest.yaml`、`grpc.yaml`） |
| `check_exp.sh` | 測る前の確認（net1 の MAC と、トレース1件の応答） |
| `run_exp.sh` | 1つの実験を測る（NetBlocks → REST → gRPC を片方ずつ） |
| `measure.py` | E2E の時間を測る（並行数1）。s0 の `/metrics` から内訳も出す |
| `docker-test/`、`nb_test*.py`、`libnb_test.py` | 初期の確認用（前の版の API）。今は使っていない |

µBench 本体で変えたところ：
- `ServiceCell/CellController-mp.py`：`request_method == "netblocks"` の分岐と `handle`。gRPC 版の修正（下）。
- `ServiceCell/ExternalServiceExecutor.py`：`request_NetBlocks`。gRPC 版の修正（下）。
- `CustomFunctions/FixedLoader.py`（新規）：応答を固定の大きさ（500 B）にする内部処理。

net-blocks（submodule、自分の fork）は **`feature/mubench-rpc`** ブランチを使う。中身は次の2つ：
- RPC モジュール（`feature/rpc-module`）：要求の番号、メソッドの振り分け、状態コード、知らない相手の受け付け。
- 接続のない相手から届いたフレームで `abort()` せず、捨てる修正（`feature/mubench` から）。

## 仕組み

**NetBlocks-RPC（nb.py と RPC モジュール）**

- ヘッダ（26 バイト = udp-oe の 22 B ＋ RPC の 4 B）に、要求の番号（`rpc_req_id`）、メソッドの番号、種類（要求 / 返事 / エラー）が入る。
  相手は Ethernet の宛先・送り元 MAC で特定し、ID の欄（routing）は載せない（v6 までは ID 8 B を載せて 34 B だった）。
  中身は最大 998 B（1フレーム 1024 − 26）。超えると送らずにエラーにする。
- 返事は要求の番号で「待っている呼び出し」に渡される。返事の取り違えがなく、複数のスレッドが同時に `call` できる。
  時間切れで諦めた呼び出しへの、遅れて届いた返事は捨てられる。
- 呼ばれる側は待ち受けの接続を持つので、前もって接続していない相手（作り直された呼び出し元など）からの要求も受け付ける。
- `handle` が例外を出すと、エラーの状態が返る。呼ぶ側は `(成功したか, 本文)` を受け取る。時間切れは 30 秒（gunicorn と同じ）。
- 受信は「待っているスレッド自身」が進める（`call` は返事待ちの間、serve のスレッドは要求がない間）。
  受信専用のスレッドを置く形は、スレッドの受け渡しで1往復が約10倍遅くなったのでやめた。
- 呼ばれる側（`NB_SERVE=1`）は busy-poll（待っている間も CPU を1つ使う）。
- 1往復（100 B、Python から）は p50 で約 17 µs（dummy の上の macvlan）。

**宛先（名前 → IP → MAC）**

- 名前 → Pod の IP：サービスごとの **Headless Service**（DNS が Pod の IP を直接返す）。
  各 Pod は起動時に、workmodel の全サービスを DNS で引いて接続する（`publishNotReadyAddresses` で、Ready 前から引ける）。
- IP → ID → MAC：ID は IPv4 の4バイト、MAC は `02:00` ＋ ID の4バイト（nb.py の `ip_id` / `id_mac`）。NetBlocks には MAC そのもの（`mac_host_id`、64bit）を渡し、ヘッダに ID の欄は載せない（routing OFF）。
- 各 Pod の net1 の MAC は、initContainer（`set_mac.py`、`NET_ADMIN` はここだけ）が自分の IP から付ける。NAD は1つで、MAC を指定しない。
- フレームは macvlan によって、宛先の MAC を持つ Pod にだけ届く（フラッディングに頼らない）。

**比べる3つの版**（中身はどれも同じトレースの部分木の JSON）

| 版 | 運び方 | 入口の HTTP |
|---|---|---|
| NetBlocks-RPC | `nb__rpc_call` の中身として、Ethernet 直 | Flask の開発用サーバ |
| REST | HTTP の POST の本文。Service（ClusterIP、kube-proxy）経由 | gunicorn |
| gRPC | Protocol Buffers の文字列の欄（`message`）。HTTP/2。Service 経由 | Flask の開発用サーバ |

元の µBench の gRPC 版は動かなかった（`app.logger.info.info`、`run_external_service` の引数不足、トレース非対応、
`external_services` に載った相手としか接続しない）ので直した（コードに `[gRPC 修正]` の印）。

## 作り方

```bash
make -C netblocks                                              # libnb.so（初回は数分）
docker build -t mubench-rest:phase03-metrics-v1 ServiceCell    # 土台（µBench 本体）
docker build -f netblocks/Dockerfile -t mubench-nb:v7 .
docker save mubench-nb:v7 | sudo microk8s ctr image import -
```

g++ 15（Ubuntu 26.04 など）でも通るよう、Makefile で `-include cstdint` を付けている（BuildIt 側の不備）。

## 測り方（例：zen2 で、初めから）

```bash
# 1. 取ってくる（初めて）／最新にする（2回目以降）
git clone --recurse-submodules -b feature/nb-rpc https://github.com/miyoshino/muBench.git && cd muBench
#   または: cd muBench && git fetch && git switch feature/nb-rpc && git pull && git submodule update --init --recursive

# 2. トレースを展開する
unzip -q Examples/Alibaba/traces-mbench.zip -d Examples/Alibaba/ -x '__MACOSX/*'

# 3. 作る（上の「作り方」）

# 4. MicroK8s と仮想 IF（nb0、再起動すると消える）
sudo microk8s enable dns community && sudo microk8s enable multus
sudo ip link add nb0 type dummy && sudo ip link set nb0 up
microk8s kubectl get nodes -o wide         # ノード名（NAME）と IP（INTERNAL-IP）を控える

# 5. 実験の YAML を作る（使うサービスだけ。トレースのコピーも作る）
T=Examples/Alibaba/traces-mbench/seq; N=<ノード名>
python3 netblocks/k8s_gen.py $T/app16/service_graph.json exp1 --node $N --master nb0 --traces $T/app16/trace00640.json
python3 netblocks/k8s_gen.py $T/app8/service_graph.json  exp2 --node $N --master nb0 --traces $T/app8/trace00001.json
python3 netblocks/k8s_gen.py $T/app18/service_graph.json exp3 --node $N --master nb0 \
    --traces $T/app18/trace00004.json $T/app18/trace00007.json $T/app18/trace00031.json \
             $T/app18/trace00008.json $T/app18/trace00153.json $T/app18/trace00001.json $T/app18/trace00289.json

# 6. 確認（MAC が IP から計算した値と一致し、200 が返るか）
bash netblocks/check_exp.sh exp1 <IP>

# 7. 測る（NetBlocks → REST → gRPC の順。MODES="nb rest" のように絞れる）
R=../results/mubench/<日付>
bash netblocks/run_exp.sh exp1 <IP> 10000 $R
bash netblocks/run_exp.sh exp2 <IP> 10000 $R
bash netblocks/run_exp.sh exp3 <IP> 10000 $R each     # トレースごとに分けて測る（/metrics の内訳も分かれる）
```

入口の NodePort は NetBlocks 版 31120、REST 版 31121、gRPC 版 31122。途中で止めたら、
`microk8s kubectl get ns | grep mub` で残った namespace を消してから、やり直す。

論文用の3つの実験（自分を呼ぶ部分のないトレース）：

| 実験 | トレース | 形 |
|---|---|---|
| exp1 | app16/trace00640 | s0 → s9（1回の呼び出し） |
| exp2 | app8/trace00001 | s0 → s10 → s3（使えるトレースで一番多い形、1029件） |
| exp3 | app18 の 00004, 00007, 00031, 00008, 00153, 00001, 00289 | s0 → {s29, s8 → s4 ×1〜7}（呼び出し3〜9回） |

## 分かったこと

- zen2（1ノード、前の版：udp-oe、v3、各1万件）では、サービス間の呼び出し時間（external、平均）は
  REST 4.83 ms に対し NetBlocks 1.02 ms（exp1）。exp3 の E2E の p50 は、呼び出し1回あたり
  REST 3.34 ms、NetBlocks 0.49 ms 増えた（9回で 35.99 ms 対 7.82 ms）。RPC の版（v6）と gRPC で取り直す。
- NetBlocks の通信そのものは数十 µs。external の残りと E2E の大半は、µBench の Python の処理
  （要求ごとのスレッド作成、ログ、JSON など）。
- busy-poll のため、呼ばれる側のサービスの数が CPU コアの数を超えると、NetBlocks 版が大きく遅くなる
  （ノートPC の 4 CPU で app9 の最大トレース：REST 430 ms に対し NetBlocks 2167 ms）。
- ノートPC（WSL2）の数字は、測るたびに大きく変わる（gRPC の exp1 の p50 が 6.4〜17.5 ms）。比べるのは zen2 で。
- Alibaba のトレース（seq 11,451件）の 56% は、サービスが自分自身を呼ぶ。今の設定（1プロセス・1スレッド）では
  どの版も動かないので除いている。自分を呼ばないトレースの深さは最大2。

## 制約と今後

| 項目 | 内容 |
|---|---|
| Pod の作り直し | 呼ばれる側が作り直されると、呼ぶ側は古い IP（MAC）に送り続ける（起動時に1回 DNS を引くだけのため）。呼び出し元の作り直しは、RPC の受け付けで問題ない。将来は EndpointSlice の監視（kube-proxy と同じ考え方）で追従する |
| 自作の CNI | net1 の MAC を付ける処理を、initContainer から、macvlan の後に連結する CNI プラグインに移す |
| 自分を呼ぶトレース | 自分宛ての接続と、`call` の待ち中に要求を処理する仕組みが要る。REST・gRPC 版はスレッド数（`TN`）を増やす |
| busy-poll | 待つときは眠る版（`poll()`）を別ブランチで作って比べる |
| マルチノード | 今の評価は1ノード（macvlan の親が dummy）。複数ノードでは、親を物理 NIC にして nodeSelector を外す |
| 大きいメッセージ | 998 B を超えるトレースは使えない（RPC モジュールに分割はない） |
| RPC の信頼性 | `rpc_none`（再送なし）。同じノードの macvlan 同士では、フレームはほぼ失われない |
