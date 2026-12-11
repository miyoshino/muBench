"""
アプリのサービス一覧から、Kubernetes の YAML を作る（NetBlocks 版・REST 版・gRPC 版）。

使い方（muBench/ で実行）:
  python3 netblocks/k8s_gen.py Examples/Alibaba/traces-mbench/seq/app5/service_graph.json app5
  → netblocks/build/k8s/app5/nb.yaml   （namespace mub-nb-app5、入口 31120）
     netblocks/build/k8s/app5/rest.yaml （namespace mub-rest-app5、入口 31121）
  microk8s kubectl apply -f netblocks/build/k8s/app5/nb.yaml

入力は service_graph.json（Alibaba）でも workmodel.json でもよい（キーがサービス名で、
"external_services" があれば使う）。内部処理は全サービス fixed_loader に置き換える。

--traces を付けると、そのトレースに出てくるサービス（＋ s0）だけを YAML にする（呼ばれないサービスを
置かない）。トレースは measure.py で使えるよう、次の場所にコピーする:
  netblocks/build/k8s/<名前>/traces/           … 全部まとめて測るとき
  netblocks/build/k8s/<名前>/each/<トレース名>/ … 1本ずつ測るとき（/metrics の内訳をトレースごとに分ける）
  例: python3 netblocks/k8s_gen.py Examples/Alibaba/traces-mbench/seq/app16/service_graph.json exp1 \
          --traces Examples/Alibaba/traces-mbench/seq/app16/trace00640.json

別のマシンでは --node（Kubernetes のノード名）と --master（macvlan の親にする IF）を指定する。

NetBlocks 版の宛先の決め方:
  名前 → Pod の IP … サービスごとの Headless Service（DNS が Pod の IP を直接返す）
  IP → MAC         … nb.py の ip_id / id_mac で計算。各 Pod の net1 の MAC は、initContainer（set_mac.py）が
                     自分の IP から付ける。NAD は1つだけで、MAC は指定しない
"""
import argparse
import json
import os
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
ENTRY = "s0"   # 入口（HTTP で受けるサービス）。µBench・Alibaba では s0


def indent(text, spaces):
    """複数行の文字列を、YAML のブロック（|）に入れられるよう字下げする。"""
    return "\n".join(" " * spaces + line if line else "" for line in text.splitlines())


def make_workmodel(graph, request_method, response_bytes):
    """サービス一覧 → µBench の workmodel（内部処理は fixed_loader）。"""
    workmodel = {}
    for name, entry in graph.items():
        workmodel[name] = {
            "external_services": entry.get("external_services", []),
            "internal_service": {"fixed_loader": {"response_bytes": response_bytes}},
            "request_method": request_method,
            "url": name,          # REST 版はこの名前の Kubernetes Service を呼ぶ
            "path": "/api/v1",
        }
    return workmodel


def deployment(name, namespace, image, nb, node):
    """1サービス分の Deployment。nb=True なら NetBlocks 用の部分（net1・NET_RAW・環境変数）を足す。"""
    annotations = '        prometheus.io/scrape: "true"\n        prometheus.io/port: "8080"\n'
    env = (f"            - {{name: APP, value: {name}}}\n"
           f"            - {{name: ZONE, value: default}}\n"
           f"            - {{name: K8S_APP, value: {name}}}\n"
           f'            - {{name: PN, value: "1"}}\n'
           f'            - {{name: TN, value: "1"}}\n')
    security = ""
    init = ""
    if nb:
        annotations += "        k8s.v1.cni.cncf.io/networks: '[{\"name\":\"nb-net\",\"interface\":\"net1\"}]'\n"
        pod_ip = "            - {name: POD_IP, valueFrom: {fieldRef: {fieldPath: status.podIP}}}\n"  # 自分の IP（Downward API）
        env += "            - {name: NB_INTERFACE, value: net1}\n" + pod_ip
        if name != ENTRY:
            env += '            - {name: NB_SERVE, value: "1"}\n'   # 入口以外は呼ばれる側にもなる
        security = "          securityContext:\n            capabilities:\n              add: [NET_RAW]\n"
        # 本体より先に1回だけ動き、net1 の MAC を自分の IP から付ける。MAC を変える権限（NET_ADMIN）はここにだけ
        init = (f"      initContainers:\n"
                f"        - name: set-mac\n"
                f"          image: {image}\n"
                f"          imagePullPolicy: Never\n"
                f"          command: [python3, /netblocks/set_mac.py]\n"
                f"          env:\n{pod_ip}"
                f"          securityContext:\n            capabilities:\n              add: [NET_ADMIN]\n")
    return f"""apiVersion: apps/v1
kind: Deployment
metadata:
  name: {name}
  namespace: {namespace}
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels: {{app: {name}}}
  template:
    metadata:
      labels: {{app: {name}}}
      annotations:
{annotations}    spec:
      nodeSelector:
        kubernetes.io/hostname: {node}
{init}      containers:
        - name: {name}
          image: {image}
          imagePullPolicy: Never
          env:
{env}          ports:
            - {{name: http, containerPort: 8080}}
{security}          startupProbe:
            httpGet: {{path: /metrics, port: 8080}}
            periodSeconds: 2
            failureThreshold: 30
          readinessProbe:
            tcpSocket: {{port: 8080}}
            periodSeconds: 3
          resources:
            requests: {{cpu: 100m, memory: 128Mi}}
            limits: {{cpu: "1", memory: 512Mi}}
          volumeMounts:
            - {{name: workmodel, mountPath: /app/MSConfig}}
            - {{name: functions, mountPath: /app/MSConfig/InternalServiceFunctions}}
      volumes:
        - name: workmodel
          configMap: {{name: workmodel}}
        - name: functions
          configMap: {{name: internal-services}}
"""


def nad(namespace, master):
    """NetBlocks 版：net1（macvlan）の設定。全サービスで1つ。MAC は initContainer が付けるので、ここでは決めない。"""
    return f"""apiVersion: k8s.cni.cncf.io/v1
kind: NetworkAttachmentDefinition
metadata:
  name: nb-net
  namespace: {namespace}
spec:
  config: |
    {{"cniVersion": "0.3.1", "name": "nb-net", "plugins": [
      {{"type": "macvlan", "master": "{master}", "mode": "bridge", "ipam": {{}}}}]}}
"""


def headless_service(name, namespace):
    """NetBlocks 版：名前 → Pod の IP を DNS で引くための Headless Service（clusterIP: None）。
    publishNotReadyAddresses：Pod が Ready になる前から DNS に載せる。各 Pod は起動の途中で相手の IP を引くので、
    これがないと、お互いに「相手が Ready になるのを待つ」状態で止まる。"""
    return f"""apiVersion: v1
kind: Service
metadata:
  name: {name}
  namespace: {namespace}
spec:
  clusterIP: None
  publishNotReadyAddresses: true
  selector: {{app: {name}}}
  ports:
    - {{name: http, port: 8080}}
"""


def service(name, namespace, node_port=None, service_name=None, grpc=False):
    """Kubernetes の Service。node_port があれば外から入れる入口（NodePort）にする。
    grpc=True なら、gRPC のポート（µBench の 51313）も開ける（gRPC 版は url:51313 で相手を呼ぶ）。"""
    grpc_port = "    - {name: grpc, port: 51313, targetPort: 51313}\n" if grpc else ""
    if node_port:
        return f"""apiVersion: v1
kind: Service
metadata:
  name: {service_name or name}
  namespace: {namespace}
spec:
  type: NodePort
  selector: {{app: {name}}}
  ports:
    - {{name: http, port: 80, targetPort: 8080, nodePort: {node_port}}}
{grpc_port}"""
    return f"""apiVersion: v1
kind: Service
metadata:
  name: {name}
  namespace: {namespace}
spec:
  selector: {{app: {name}}}
  ports:
    - {{name: http, port: 80, targetPort: 8080}}
{grpc_port}"""


def configmaps(namespace, workmodel, loader_source):
    return f"""apiVersion: v1
kind: ConfigMap
metadata:
  name: workmodel
  namespace: {namespace}
data:
  workmodel.json: |
{indent(json.dumps(workmodel, indent=2), 4)}
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: internal-services
  namespace: {namespace}
data:
  FixedLoader.py: |
{indent(loader_source, 4)}
"""


def generate(graph, mode, namespace, node_port, image, response_bytes, node, master):
    """1つのモード（nb / rest / grpc）分の YAML を、--- でつないだ1つの文字列にして返す。"""
    nb = (mode == "nb")
    grpc = (mode == "grpc")
    loader = open(os.path.join(HERE, "..", "CustomFunctions", "FixedLoader.py")).read()
    request_method = {"nb": "netblocks", "rest": "rest", "grpc": "grpc"}[mode]
    workmodel = make_workmodel(graph, request_method, response_bytes)
    parts = [f"apiVersion: v1\nkind: Namespace\nmetadata:\n  name: {namespace}\n",
             configmaps(namespace, workmodel, loader)]
    if nb:
        parts.append(nad(namespace, master))
    for name in graph:
        parts.append(deployment(name, namespace, image, nb, node))
        if nb:
            parts.append(headless_service(name, namespace))     # 名前 → Pod の IP
            if name == ENTRY:                                   # 入口（名前は Headless Service と分ける）
                parts.append(service(name, namespace, node_port, service_name=f"{name}-entry"))
        elif name == ENTRY:
            parts.append(service(name, namespace, node_port, grpc=grpc))   # 入口
        else:
            parts.append(service(name, namespace, grpc=grpc))   # REST・gRPC 版は名前で呼ぶので Service が要る
    return "---\n".join(parts)


def services_in(trace_paths):
    """トレースの木に出てくるサービス名を全部集める（入口の s0 も入れる）。"s4__16360" → "s4"。"""
    used = {ENTRY}

    def walk(node):
        for group in node:
            for key, child in group.items():
                used.add(key.split("__")[0])
                walk(child)

    for path in trace_paths:
        trace = json.load(open(path))
        walk(trace[list(trace)[0]])
    return used


def copy_traces(trace_paths, out_dir):
    """measure.py に渡せるよう、トレースを traces/（まとめて）と each/<名前>/（1本ずつ）にコピーする。"""
    for sub in ("traces", "each"):
        shutil.rmtree(os.path.join(out_dir, sub), ignore_errors=True)   # 前回のコピーを消す
    for path in trace_paths:
        name = os.path.basename(path)                                     # "trace00640.json"
        one = os.path.join(out_dir, "each", os.path.splitext(name)[0])
        for folder in (os.path.join(out_dir, "traces"), one):
            os.makedirs(folder, exist_ok=True)
            shutil.copy(path, folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("graph", help="service_graph.json または workmodel.json")
    parser.add_argument("name", help="出力の名前（namespace とフォルダ名に使う。例 app5）")
    parser.add_argument("--image", default="docker.io/library/mubench-nb:v6")
    parser.add_argument("--nb-port", type=int, default=31120, help="NetBlocks 版の入口の NodePort")
    parser.add_argument("--rest-port", type=int, default=31121, help="REST 版の入口の NodePort")
    parser.add_argument("--grpc-port", type=int, default=31122, help="gRPC 版の入口の NodePort")
    parser.add_argument("--response-bytes", type=int, default=500, help="fixed_loader の応答の大きさ")
    parser.add_argument("--traces", nargs="+", help="このトレースで呼ばれるサービスだけを置く（ファイルを並べる）")
    parser.add_argument("--node", default="kobaslaptop", help="Pod を置く Kubernetes のノード名")
    parser.add_argument("--master", default="eth0", help="macvlan の親にするホストの IF（例 nb0）")
    args = parser.parse_args()

    graph = json.load(open(args.graph))
    out_dir = os.path.join(HERE, "build", "k8s", args.name)
    os.makedirs(out_dir, exist_ok=True)
    if args.traces:
        used = services_in(args.traces)
        graph = {name: entry for name, entry in graph.items() if name in used}
        copy_traces(args.traces, out_dir)
        print(f"{len(args.traces)} traces -> services {list(graph)}")
    for mode, port in (("nb", args.nb_port), ("rest", args.rest_port), ("grpc", args.grpc_port)):
        path = os.path.join(out_dir, f"{mode}.yaml")
        with open(path, "w") as f:
            f.write(generate(graph, mode, f"mub-{mode}-{args.name}", port, args.image, args.response_bytes,
                             args.node, args.master))
        print(f"wrote {path}  ({len(graph)} services, namespace mub-{mode}-{args.name}, entry :{port})")


if __name__ == "__main__":
    main()
