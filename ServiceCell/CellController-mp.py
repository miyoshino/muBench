from __future__ import print_function

import argparse
import json
import os
import sys
import time
import traceback
from threading import Thread
from concurrent import futures
#from multiprocessing import Array, Manager, Value

import gunicorn.app.base
from flask import Flask, Response, json, make_response, request
import prometheus_client
from prometheus_client import CollectorRegistry, Summary, multiprocess, Histogram

from ExternalServiceExecutor import init_REST, init_gRPC, init_NetBlocks, run_external_service
from InternalServiceExecutor import run_internal_service

import mub_pb2_grpc as pb2_grpc
import mub_pb2 as pb2
import grpc
# Configuration of global variables

jaeger_headers_list = [
    'x-request-id',
    'x-b3-traceid',
    'x-b3-spanid',
    'x-b3-parentspanid',
    'x-b3-sampled',
    'x-b3-flags',
    'x-datadog-trace-id',
    'x-datadog-parent-id',
    'x-datadog-sampling-priority',
    'x-ot-span-context',
    'grpc-trace-bin',
    'traceparent',
    'x-cloud-trace-context',
]

# Flask APP
app = Flask(__name__)
ID = os.environ["APP"]
ZONE = os.environ["ZONE"]  # Pod Zone
K8S_APP = os.environ["K8S_APP"]  # K8s label app
PN = os.environ["PN"] # Number of processes
TN = os.environ["TN"] # Number of thread per process
traceEscapeString = "__"

#globalDict=Manager().dict()
globalDict=dict()
def read_config_files():
    res = dict()
    with open('MSConfig/workmodel.json') as f:
        workmodel = json.load(f)
        # shrink workmodel
        for service in workmodel:
            app.logger.info(f'service: {service}')
            if service==ID:
                res[service]=workmodel[service]
            else:
                res[service]={"url":workmodel[service]["url"],"path":workmodel[service]["path"]}
    return res
globalDict['work_model'] = read_config_files()    # must be shared among processes for hot update

if "request_method" in globalDict['work_model'][ID].keys():
    request_method = globalDict['work_model'][ID]["request_method"].lower()
else:
    request_method = "rest"

########################### PROMETHEUS METRICS
registry = CollectorRegistry()

CONTENT_TYPE_LATEST = str('text/plain; version=0.0.4; charset=utf-8')
RESPONSE_SIZE = Summary('mub_response_size', 'Response size',
                        ['zone', 'app_name', 'method', 'endpoint', 'from', 'kubernetes_service'], registry=registry
                        )

INTERNAL_PROCESSING = Summary('mub_internal_processing_latency_milliseconds', 'Latency of internal service',
                           ['zone', 'app_name', 'method', 'endpoint'],registry=registry
                           )
EXTERNAL_PROCESSING = Summary('mub_external_processing_latency_milliseconds', 'Latency of external services',
                           ['zone', 'app_name', 'method', 'endpoint'], registry=registry
                           )
REQUEST_PROCESSING = Summary('mub_request_processing_latency_milliseconds', 'Request latency including external and internal service',
                           ['zone', 'app_name', 'method', 'endpoint', 'from', 'kubernetes_service'],registry=registry
                           )

buckets=[0.5, 1, 10, 100 ,1000, 10000, float("inf")] 
INTERNAL_PROCESSING_BUCKET = Histogram('mub_internal_processing_latency_milliseconds_bucket', 'Latency of internal service',
                           ['zone', 'app_name', 'method', 'endpoint'],registry=registry,buckets=buckets
                           )
EXTERNAL_PROCESSING_BUCKET = Histogram('mub_external_processing_latency_milliseconds_bucket', 'Latency of external services',
                           ['zone', 'app_name', 'method', 'endpoint'], registry=registry,buckets=buckets
                           )
REQUEST_PROCESSING_BUCKET = Histogram('mub_request_processing_latency_milliseconds_bucket', 'Request latency including external and internal service',
                           ['zone', 'app_name', 'method', 'endpoint', 'from', 'kubernetes_service'],registry=registry,buckets=buckets
)


@app.route(f"{globalDict['work_model'][ID]['path']}", methods=['GET','POST'])
def start_worker():
    global globalDict
    
    try:
        start_request_processing = time.time()
        app.logger.info('Request Received')
        
        query_string = request.query_string.decode()
        behaviour_id = request.args.get('bid', default = 'default', type = str)
        
        # default behaviour
        my_work_model = globalDict['work_model'][ID]
        my_service_graph = my_work_model['external_services'] 
        my_internal_service = my_work_model['internal_service']

        # update internal service behaviour
        if behaviour_id != 'default' and "alternative_behaviors" in my_work_model.keys():
                if behaviour_id in my_work_model['alternative_behaviors'].keys():
                    if "internal_services" in my_work_model['alternative_behaviors'][behaviour_id].keys():
                        my_internal_service = my_work_model['alternative_behaviors'][behaviour_id]['internal_service']

        # trace context propagation
        jaeger_headers = dict()
        for jhdr in jaeger_headers_list:
            val = request.headers.get(jhdr)
            if val is not None:
                jaeger_headers[jhdr] = val

        # if POST check the presence of a trace
        trace=dict()
        if request.method == 'POST':
            trace = request.json
            # sanity_check
            assert len(trace.keys())==1, 'bad trace format'
            assert ID == list(trace)[0].split(traceEscapeString)[0], "bad trace format, ID"
            trace[ID] = trace[list(trace)[0]] # We insert 1 more key "s0": [value] 
            
        if len(trace)>0:
        # trace-driven request
            n_groups = len(trace[ID])
            my_service_graph = list()
            for i in range(0,n_groups):
                group = trace[ID][i]
                group_dict = dict()
                group_dict['seq_len'] = len(group)
                group_dict['services'] = list(group.keys())
                my_service_graph.append(group_dict)
        else:
            # update external service behaviour
            if behaviour_id != 'default' and "alternative_behaviors" in my_work_model.keys():
                if behaviour_id in my_work_model['alternative_behaviors'].keys():
                    if "external_services" in my_work_model['alternative_behaviors'][behaviour_id].keys():
                        my_service_graph = my_work_model['alternative_behaviors'][behaviour_id]['external_services']

        # Execute the internal service
        app.logger.info("*************** INTERNAL SERVICE STARTED ***************")
        start_local_processing = time.time()
        body = run_internal_service(my_internal_service)
        local_processing_latency = time.time() - start_local_processing
        INTERNAL_PROCESSING.labels(ZONE, K8S_APP, request.method, request.path).observe(local_processing_latency*1000)
        INTERNAL_PROCESSING_BUCKET.labels(ZONE, K8S_APP, request.method, request.path).observe(local_processing_latency*1000)
        RESPONSE_SIZE.labels(ZONE, K8S_APP, request.method, request.path, request.remote_addr, ID).observe(len(body))
        app.logger.info("len(body): %d" % len(body))
        app.logger.info("############### INTERNAL SERVICE FINISHED! ###############")

        # Execute the external services
        start_external_request_processing = time.time()
        app.logger.info("*************** EXTERNAL SERVICES STARTED ***************")
        
        if len(my_service_graph) > 0:
            if len(trace)>0:
                service_error_dict = run_external_service(my_service_graph,globalDict['work_model'],query_string,trace[ID],app, jaeger_headers)
            else:
                service_error_dict = run_external_service(my_service_graph,globalDict['work_model'],query_string,dict(),app, jaeger_headers)
            if len(service_error_dict):
                app.logger.error(service_error_dict)
                app.logger.error("Error in request external services")
                app.logger.error(service_error_dict)
                return make_response(json.dumps({"message": "Error in external services request"}), 500)
        app.logger.info("############### EXTERNAL SERVICES FINISHED! ###############")

        response = make_response(body)
        response.mimetype = "text/plain"
        EXTERNAL_PROCESSING.labels(ZONE, K8S_APP, request.method, request.path).observe((time.time() - start_external_request_processing)*1000)
        EXTERNAL_PROCESSING_BUCKET.labels(ZONE, K8S_APP, request.method, request.path).observe((time.time() - start_external_request_processing)*1000)
        
        REQUEST_PROCESSING.labels(ZONE, K8S_APP, request.method, request.path, request.remote_addr, ID).observe((time.time() - start_request_processing)*1000)
        REQUEST_PROCESSING_BUCKET.labels(ZONE, K8S_APP, request.method, request.path, request.remote_addr, ID).observe((time.time() - start_request_processing)*1000)

        # Add trace context propagation headers to the response
        response.headers.update(jaeger_headers)

        return response
    except Exception as err:
        app.logger.error("Error in start_worker", err)
        # app.logger.error(traceback.format_exc())
        return json.dumps({"message": "Error"}), 500

# Prometheus
@app.route('/metrics')
def metrics():
    # Keep the scrape collector separate from the registry holding the metric
    # objects; otherwise each worker's local samples are exported twice.
    scrape_registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(scrape_registry)
    return Response(prometheus_client.generate_latest(scrape_registry), mimetype=CONTENT_TYPE_LATEST)

# Custom Gunicorn application: https://docs.gunicorn.org/en/stable/custom.html
class HttpServer(gunicorn.app.base.BaseApplication):
    def __init__(self, app, options=None):
        self.options = options or {}
        self.application = app
        super().__init__()

    def load_config(self):
        config = {key: value for key, value in self.options.items()
                  if key in self.cfg.settings and value is not None}
        for key, value in config.items():
            self.cfg.set(key.lower(), value)

    def load(self):
        return self.application

# GRPC (no multi-process)
gRPC_port = 51313
class gRPCThread(Thread, pb2_grpc.MicroServiceServicer):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=int(TN)))

    def __init__(self):
        Thread.__init__(self)

    def GetMicroServiceResponse(self, req, context):
        try:
            start_request_processing = time.time()
            app.logger.info('Request Received')   # [gRPC 修正] 元は app.logger.info.info で、毎回エラーになっていた
            message = req.message
            remote_address = context.peer().split(":")[1]
            app.logger.info(f'I am service: {ID} and I received this message: --> "{message}"')

            # [gRPC 修正] トレースが届いたら読む（JSON でなければ、トレースなしとして workmodel の通りに動く）
            #  start_worker（HTTP の入口）・NetBlocks 版の handle と同じ処理
            my_work_model = globalDict['work_model'][ID]
            try:
                trace = json.loads(message)
            except ValueError:
                trace = dict()
            if len(trace) > 0:
                assert len(trace.keys()) == 1, 'bad trace format'
                assert ID == list(trace)[0].split(traceEscapeString)[0], "bad trace format, ID"
                trace[ID] = trace[list(trace)[0]]
                my_service_graph = [{'seq_len': len(group), 'services': list(group.keys())} for group in trace[ID]]
                my_trace = trace[ID]
            else:
                my_service_graph = my_work_model['external_services']
                my_trace = dict()

            # Execute the internal service
            app.logger.info("*************** INTERNAL SERVICE STARTED ***************")
            start_local_processing = time.time()
            body = run_internal_service(my_work_model["internal_service"])
            local_processing_latency = time.time() - start_local_processing
            INTERNAL_PROCESSING.labels(ZONE, K8S_APP, "grpc", "grpc").observe(local_processing_latency*1000)
            RESPONSE_SIZE.labels(ZONE, K8S_APP, "grpc", "grpc", remote_address, ID).observe(len(body))
            app.logger.info("len(body): %d" % len(body))
            app.logger.info("############### INTERNAL SERVICE FINISHED! ###############")

            # Execute the external services
            app.logger.info("*************** EXTERNAL SERVICES STARTED ***************")
            start_external_request_processing = time.time()
            if len(my_service_graph) > 0:
                # [gRPC 修正] 元は引数が足りず（query_string と trace がない）、エラーになっていた
                service_error_dict = run_external_service(my_service_graph, globalDict['work_model'], "", my_trace, app)
                if len(service_error_dict):
                    app.logger.error(service_error_dict)
                    app.logger.error("Error in request external services")
                    app.logger.error(service_error_dict)
                    result = {'text': f"Error in external services request", 'status_code': False}
                    return pb2.MessageResponse(**result)
            app.logger.info("############### EXTERNAL SERVICES FINISHED! ###############")

            result = {'text': body, 'status_code': True}
            EXTERNAL_PROCESSING.labels(ZONE, K8S_APP, "grpc", "grpc").observe((time.time() - start_external_request_processing)*1000)
            REQUEST_PROCESSING.labels(ZONE, K8S_APP, "grpc", "grpc", remote_address, ID).observe(
                (time.time() - start_request_processing)*1000)
            return pb2.MessageResponse(**result)
        except Exception as err:
            app.logger.error(f"Error: in GetMicroServiceResponse, {err}")
            result = {'text': f"Error: in GetMicroServiceResponse, {str(err)}", 'status_code': False}
            return pb2.MessageResponse(**result)

    def run(self):
        pb2_grpc.add_MicroServiceServicer_to_server(self, self.server)
        self.server.add_insecure_port(f'[::]:{gRPC_port}')
        self.server.start()

if __name__ == '__main__':
    if request_method == "rest":
        init_REST(app)
        # Start Gunicorn HTTP REST Server (multi-process)
        options_gunicorn = {
            'bind': '%s:%s' % ('0.0.0.0', 8080),
            'workers': PN,
            'config': "/app/gunicorn.conf.py",
            'threads':TN
        }
        HttpServer(app, options_gunicorn).run()
    elif request_method == "grpc":
        my_work_model = globalDict['work_model'][ID]
        my_service_graph = my_work_model['external_services']
        init_gRPC(my_service_graph, globalDict['work_model'], gRPC_port,app)
        # Start the gRPC server
        grpc_thread = gRPCThread()
        grpc_thread.run()
        # Flask HTTP REST server started for Prometheus metrics and for the entry point (s0) that anyway receives REST requests from API gateway
        app.run(host='0.0.0.0', port=8080, threaded=True)
    elif request_method == "netblocks":
        # どのサービスも：NetBlocks を初期化 → workmodel の全サービスと接続 → 下流の呼び出しを NetBlocks にする
        # 呼ばれる側（NB_SERVE=1）は、さらに要求を受け付ける（handle の中で、下流をさらに呼べる）

        # ① nb.py を読み込む。netblocks/ は ServiceCell/ の外にあるので、探す場所に足す
        #    （コンテナでは NB_DIR でマウント先を指定する。なければ ../netblocks）
        NB_DIR = os.environ.get("NB_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "netblocks"))
        sys.path.append(NB_DIR)
        from nb import NetBlocks, APP_ID, ip_id, id_mac
        import socket

        def resolve(name, wait_sec=180):
            """サービス名 → その Pod の IP の一覧（Headless Service の DNS）。引けるまで待つ（相手の起動を待つため）。"""
            deadline = time.time() + wait_sec
            while True:
                try:
                    return sorted({a[4][0] for a in socket.getaddrinfo(name, None, socket.AF_INET)})
                except socket.gaierror:
                    if time.time() > deadline:
                        raise
                    time.sleep(1)

        # ② 名前 → IP は Kubernetes（DNS）に聞き、IP → ID → MAC は計算で決める（nb.py の ip_id / id_mac）
        #    workmodel には、アプリの全サービスの名前が載っている
        my_ip = os.environ.get("POD_IP") or socket.gethostbyname(socket.gethostname())
        peer_ips = {name: resolve(name) for name in globalDict['work_model'] if name != ID}
        all_ips = [my_ip] + [ip for ips in peer_ips.values() for ip in ips]
        routes = {ip_id(ip): id_mac(ip_id(ip)) for ip in all_ips}
        nb_interface = os.environ.get("NB_INTERFACE", "eth0")
        nb = NetBlocks(os.path.join(NB_DIR, "build", "libnb.so"), nb_interface, ip_id(my_ip), routes)

        # 呼ぶ相手（workmodel の自分以外の全サービス）と接続しておく。呼ぶときは、サービスごとに最初の Pod を使う。
        # 呼んでくる相手とは接続しなくてよい（RPC モジュールの待ち受けが、知らない相手の要求も受け付ける）
        conns = {}
        for name, ips in peer_ips.items():
            pod_conns = [nb.connect(ip_id(ip), APP_ID, APP_ID) for ip in ips]
            conns[name] = pod_conns[0]
        app.logger.info(f"NetBlocks ready: {ID} ip={my_ip} mac={id_mac(ip_id(my_ip))} peers={peer_ips}")

        # 下流の呼び出し（request_NetBlocks）は、サービス名で conns から接続を選ぶ
        init_NetBlocks(nb, conns, app)

        # ③ 呼ばれたときの処理。start_worker（HTTP の入口）と同じ流れを NetBlocks 用にしたもの
        def handle(message):
            """要求が届くたびに呼ばれる。内部処理 → 下流の呼び出し → 本文（bytes）を返す。
            失敗したら例外を出す（nb.py が RPC のエラーとして呼び出し元に返す）。
            message はトレースの JSON（bytes）か、トレースなしならサービス名（b"s1"）。"""
            try:
                my_work_model = globalDict['work_model'][ID]
                # トレースが届いたら読む（JSON でなければ、トレースなしとして扱う）
                try:
                    trace = json.loads(message.decode())   # bytes → 文字列 → 辞書
                except ValueError:
                    trace = dict()
                if len(trace) > 0:
                    # start_worker と同じ確認と、呼び出しの木から「自分が呼ぶ相手」を作る処理
                    assert len(trace.keys()) == 1, 'bad trace format'
                    assert ID == list(trace)[0].split(traceEscapeString)[0], "bad trace format, ID"
                    trace[ID] = trace[list(trace)[0]]
                    my_service_graph = [{'seq_len': len(group), 'services': list(group.keys())} for group in trace[ID]]
                    my_trace = trace[ID]
                else:
                    my_service_graph = my_work_model['external_services']   # トレースなし：workmodel の通り
                    my_trace = dict()

                # 内部処理
                body = run_internal_service(my_work_model["internal_service"])

                # 下流の呼び出し（呼ぶ相手がいれば）。ここで NetBlocks の call が入れ子で使われる
                if len(my_service_graph) > 0:
                    service_error_dict = run_external_service(my_service_graph, globalDict['work_model'], "", my_trace, app)
                    if len(service_error_dict):
                        raise RuntimeError(f"error in external services {service_error_dict}")
                return body.encode()             # 成功：本文だけ返す（成功・失敗は RPC のヘッダで伝わる）
            except Exception as err:
                app.logger.error(f"NetBlocks handle error: {err}")
                raise                            # 失敗：nb.py が RPC のエラーを返す

        # 呼ばれる側だけ要求を受け付ける（入口の s0 は HTTP で受けるので不要。受け付けると CPU を使い続けるため）
        if os.environ.get("NB_SERVE", "0") == "1":
            nb.start_serving(handle)
            app.logger.info("NetBlocks serving started")

        # Flask HTTP REST server started for Prometheus metrics and for the entry point (s0) that anyway receives REST requests from API gateway
        app.run(host='0.0.0.0', port=8080, threaded=True)
    else:
        app.logger.info("Error: Unsupported request method")
        sys.exit(0)
