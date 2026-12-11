#!/usr/bin/env bash
# 1つの実験を測る：NetBlocks 版 → REST 版 → gRPC 版の順に「置く → 測る → 片付ける」。同時には動かさない。
#
# 使い方（muBench/ で実行。先に k8s_gen.py --traces で <実験名> の YAML を作っておく）:
#   bash netblocks/run_exp.sh exp1 172.31.21.3 200 ../results/mubench/20261212
#   bash netblocks/run_exp.sh exp3 172.31.21.3 200 ../results/mubench/20261212 each
#     $1 = 実験名（netblocks/build/k8s/<実験名>/）
#     $2 = ノードの IP
#     $3 = 繰り返し回数（measure.py に渡す）
#     $4 = 結果を置くフォルダ
#     $5 = each を付けると、トレースを1本ずつ測る（/metrics の内訳をトレースごとに分けたいとき）
# 結果: <フォルダ>/<実験名>-<nb|rest|grpc>.csv と -breakdown.json
#       （each のときは <実験名>-<nb|rest|grpc>-<トレース名>.csv など）
set -u
EXP=$1
IP=$2
REPEAT=$3
OUT=$4
EACH=${5:-}
DIR=netblocks/build/k8s/$EXP
K="microk8s kubectl"

# 測る版。MODES="nb rest" のように環境変数で絞れる
for mode in ${MODES:-nb rest grpc}; do
    case $mode in nb) port=31120 ;; rest) port=31121 ;; grpc) port=31122 ;; esac
    ns=mub-$mode-$EXP
    echo "===== $EXP $mode ====="

    # 置いて、全部の Deployment がそろうまで待つ
    $K apply -f $DIR/$mode.yaml
    $K -n $ns wait --for=condition=available deploy --all --timeout=300s
    sleep 5   # 入口（NodePort）の準備を待つ

    # 測る
    if [ "$EACH" = each ]; then
        for t in $DIR/each/trace*; do
            python3 netblocks/measure.py http://$IP:$port/api/v1 $t $REPEAT $OUT/$EXP-$mode-$(basename $t).csv
        done
    else
        python3 netblocks/measure.py http://$IP:$port/api/v1 $DIR/traces $REPEAT $OUT/$EXP-$mode.csv
    fi

    # 片付ける（次の版を、クリーンな状態で動かすため）
    $K delete namespace $ns
done
