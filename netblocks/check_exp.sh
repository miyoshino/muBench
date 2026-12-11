#!/usr/bin/env bash
# 測る前の確認：NetBlocks 版を置き、net1 の MAC とトレース1件の応答を確かめてから片付ける。
#
# 使い方（muBench/ で実行。先に k8s_gen.py --traces で <実験名> の YAML を作っておく）:
#   bash netblocks/check_exp.sh exp1 172.31.21.3
#     $1 = 実験名（netblocks/build/k8s/<実験名>/）
#     $2 = ノードの IP（入口の NodePort 31120 に送る）
set -u
EXP=$1
IP=$2
DIR=netblocks/build/k8s/$EXP
NS=mub-nb-$EXP
K="microk8s kubectl"

# 1. NetBlocks 版を置き、全部の Deployment がそろうまで待つ
$K apply -f $DIR/nb.yaml
$K -n $NS wait --for=condition=available deploy --all --timeout=300s
sleep 5   # 入口（NodePort）の準備を待つ

# 2. 各サービスの net1 の MAC が、Pod の IP から計算した MAC（nb.py の ip_id / id_mac）と同じか
for name in $($K -n $NS get deploy -o jsonpath='{.items[*].metadata.name}'); do
    ip=$($K -n $NS get pod -l app=$name -o jsonpath='{.items[0].status.podIP}')
    actual=$($K -n $NS exec deploy/$name -- cat /sys/class/net/net1/address)
    expected=$(cd netblocks && python3 -c "from nb import ip_id, id_mac; print(id_mac(ip_id('$ip')))")
    if [ "$actual" = "$expected" ]; then echo "$name $ip net1 $actual  OK"; else echo "$name $ip net1 $actual  NG (expected $expected)"; fi
done

# 3. トレースを1件送る（200 なら OK）
trace=$(ls $DIR/traces/trace*.json | head -1)
echo -n "POST $(basename $trace) -> "
curl -s -o /dev/null -w "%{http_code}\n" -X POST -H 'Content-Type: application/json' -d @$trace http://$IP:31120/api/v1

# 4. 片付ける
$K delete namespace $NS
