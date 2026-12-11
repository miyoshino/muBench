import random
from readline import append_history_file
import requests
from concurrent.futures import ThreadPoolExecutor, wait, as_completed, FIRST_COMPLETED
import time
import grpc
import mub_pb2_grpc as pb2_grpc
import mub_pb2 as pb2
import json
from pprint import pprint


service_stub = dict()
s = requests.Session()

# NetBlocks 用（init_NetBlocks で設定される）
nb_client = None   # nb.py の NetBlocks
nb_conns = dict()  # {サービス名: nb_client.connect() で作った接続}

def init_REST(app):
    app.logger.info("Init REST function")
    global request_function
    request_function = request_REST

def init_gRPC(my_service_graph, workmodel, server_port, app):
    app.logger.info("Init gRPC function")
    global service_stub, request_function
    request_function = request_gRPC

    # [gRPC 修正] 元は workmodel の external_services に載った相手とだけ接続していた。
    # トレースで動かすと呼ぶ相手が毎回変わる（Alibaba の service_graph は external_services が空）ので、
    # workmodel の全サービスと接続しておく（NetBlocks 版と同じ）
    for service in workmodel:
        host = f'{workmodel[service]["url"]}'
        # instantiate a channel
        channel = grpc.insecure_channel(
            '{}:{}'.format(host, server_port))
        # bind the client and the server
        service_stub[service] = pb2_grpc.MicroServiceStub(channel)

def init_NetBlocks(nb, conns, app):
    app.logger.info("Init NetBlocks function")
    global request_function, nb_client, nb_conns
    request_function = request_NetBlocks
    # CellController で作った NetBlocks と、サービス名ごとの接続を覚えておく（request_NetBlocks で使う）
    nb_client = nb
    nb_conns = conns

def request_REST(service,id,work_model,s,trace,query_string, app, jaeger_context):
    try:
        service_no_escape = service.split("__")[0]
        if len(trace)==0 and len(query_string)==0:
            # default 
            return s.get(f'http://{work_model[service_no_escape]["url"]}{work_model[service_no_escape]["path"]}', headers=jaeger_context)
        elif len(trace)>0:
            # trace-driven request
            headers = {'Content-type': 'application/json', 'Accept': 'text/plain'}
            headers.update(jaeger_context)
            json_dict = dict()
            json_dict[service] = trace[id][service]
            json_payload = json.dumps(json_dict)
            if  len(query_string)==0:
                return s.post(f'http://{work_model[service_no_escape]["url"]}{work_model[service_no_escape]["path"]}',data=json_payload,headers=headers)
            else:
                return s.post(f'http://{work_model[service_no_escape]["url"]}{work_model[service_no_escape]["path"]}?{query_string}',data=json_payload,headers=headers)
        elif  len(query_string)>0:
            # request with enclosed behaviour information
            return s.get(f'http://{work_model[service_no_escape]["url"]}{work_model[service_no_escape]["path"]}?{query_string}', headers=jaeger_context)  
        else:
            r = requests.Response()
            r.status_code = 505
            return r
    except Exception as err:
        app.logger.error("Error in request external service %s -- %s" % (service, str(err)))
        r = requests.Response()
        r.status_code = 505
        return r

def request_gRPC(service,id,work_model,s,trace,query_string,app, trace_context=None):
    # [gRPC 修正] トレースがあれば、相手から先の呼び出しの木を JSON で送る（request_REST の POST と同じ中身）。
    # .proto の Message は文字列の欄（message）が1つだけなので、そこに入れる
    if len(trace) > 0:
        text = json.dumps({service: trace[id][service]})
    else:
        text = f"Hello service: {service}"
    service_no_escape = service.split("__")[0]   # "s9__13601" → "s9"
    response = service_stub[service_no_escape].GetMicroServiceResponse(pb2.Message(message=text))
    return response

class NetBlocksResponse:
    def __init__(self, status_code, text):
        self.status_code = status_code   # True / False（gRPC と同じ形）
        self.text = text                 # 本文（str）

def request_NetBlocks(service, id, work_model, s, trace, query_string, app, trace_context=None):
    if len(trace) > 0:
        # トレースあり：相手から先の呼び出しの木を JSON で送る（request_REST の POST と同じ中身）
        json_dict = dict()
        json_dict[service] = trace[id][service]
        payload = json.dumps(json_dict).encode()   # 文字列 → bytes
    else:
        # トレースなし：相手は中身を見ないので、サービス名だけ送る
        payload = service.encode()
    try:
        conn = nb_conns[service.split("__")[0]]   # "s4__16360" → "s4" の接続
        # 時間切れは gunicorn（REST 版の HTTP サーバ）の既定と同じ 30 秒にそろえる
        # （下流がさらに多くの呼び出しをする場合、3 秒では足りないことがあった）
        reply = nb_client.call(conn, payload, timeout=30)
    except KeyError:                     # workmodel にないサービス（接続を作っていない）
        app.logger.error("Error in request external service %s -- no NetBlocks connection" % service)
        return NetBlocksResponse(False, "")
    except ValueError as err:            # 大きすぎて送れない（nb.py の MAX_PAYLOAD）
        app.logger.error("Error in request external service %s -- %s" % (service, err))
        return NetBlocksResponse(False, "")
    except RuntimeError as err:          # 接続の要求の枠が全部使用中（nb.py の RPC_BUSY）
        app.logger.error("Error in request external service %s -- %s" % (service, err))
        return NetBlocksResponse(False, "")
    if reply is None:                    # 時間切れ
        app.logger.error("Error in request external service %s -- NetBlocks timeout" % service)
        return NetBlocksResponse(False, "")
    ok, body = reply                     # 成功・失敗は RPC のヘッダで届く（呼ばれた側の handle が例外なら失敗）
    return NetBlocksResponse(ok, body.decode() if ok else "")


def external_service(group,id,work_model,trace,query_string, app, trace_context):
    app.logger.info("**** Start SERVICES in thread: %s" % str(group))
    global request_function
    if group["seq_len"] < len(group["services"]):
        # Randomly select seq_len elements from services in the group
        selected_services = random.sample(group["services"], k=group["seq_len"])
    else:
        selected_services = group["services"]

    # read probabilities of services of the group, if exist
    if "probabilities" in  group.keys():
        probabilities = group["probabilities"]
    else:
        probabilities = dict()
    
    service_error_dict = dict()
    service_error_flag = False

    for service in selected_services:
        # sleep_time = random.randint(2, 5)
        # app.logger.info("**** Service: %s -- Sleep for %d" % (service, sleep_time))
        # time.sleep(sleep_time)
        try:
            # "url": "http://s0.default.svc.cluster.local",
            # "path": "/api/v1",
            if service in probabilities.keys():
                p = probabilities[service]
            else:
                p = 1
            if random.random() < p :
                # service called with probability p
                r = request_function(service,id,work_model,s,trace,query_string, app, trace_context)
                app.logger.info("Service: %s -> Status_code: %s -- len(text): %d" % (service, r.status_code, len(r.text)))
                if type(r.status_code) == bool and not r.status_code:
                    raise Exception(f"Error in external service: {service} -- (gRPC) status_code: {r.status_code}")
                elif type(r.status_code) == int and r.status_code != 200:
                    raise Exception(f"Error in external service: {service} -- (REST) status_code: {r.status_code}")

        except Exception as err:
            service_error_dict[service] = err
            service_error_flag = True
            app.logger.error("Error in request external service %s -- %s" % (service, str(err)))

    app.logger.info("#### SERVICE Done!")
    return service_error_flag, service_error_dict


def run_external_service(services_group, work_model, query_string, trace, app, trace_context=None):
    
    app.logger.info("** EXTERNAL SERVICES")
    service_error_dict = dict()
    number_of_groups = len(services_group)
    pool = ThreadPoolExecutor(number_of_groups)
    futures = list()
    id = 0
    for group in services_group:
        futures.append(pool.submit(external_service, group, id, work_model, trace, query_string, app, trace_context))
        id = id + 1
    wait(futures)
    for x in as_completed(futures):
        if x.result()[0]:
            service_error_dict.update(x.result()[1])
    app.logger.info("--------> Threads Done!")
    return service_error_dict