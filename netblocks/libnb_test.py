import ctypes
import time

# libnb.so を読み込む
lib = ctypes.CDLL("/home/kobas/research/vsw-k8s/muBench/netblocks/build/libnb.so")

received = False

# 受信したら呼ばれる関数を書く
def callback_func(event, conn):
    global received  # 外の received を書き換えるための宣言
    # event が 1（READ_READY）なら nb__read で読み、「届いた」と記録して中身を表示
    if event == 1:  # READ_READY
        buf = ctypes.create_string_buffer(1024)
        n = lib.nb__read(conn, buf, 1024)
        print(f"Received {n} bytes: {buf.raw[:n]}")
        received = True

# その関数を CFUNCTYPE で包み、変数に入れて持っておく
CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_void_p)
cb = CALLBACK(callback_func)

#　nb__establish などの argtypes / restype を設定する
lib.nb__establish.argtypes = [ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint32, CALLBACK]
lib.nb__establish.restype = ctypes.c_void_p
lib.nb__send.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
lib.nb__read.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]

# init
lib.nb__linux_runtime_init(b"v0")
# nb__my_host_id に自分の MAC（02:00:00:31:00:00 を little-endian で詰めた数）を入れる
ctypes.c_uint64.in_dll(lib, "nb__my_host_id").value = int.from_bytes(bytes.fromhex("020000310000"), "little")
lib.nb__net_init()
# conn = nb__establish(相手の MAC, 相手のアプリ番号, 自分のアプリ番号, コールバック)
conn = lib.nb__establish(int.from_bytes(bytes.fromhex("020000320000"), "little"), 8080, 8081, cb)

# ready になったら nb__send で送る
lib.nb__send(conn, b"hello", 5)
# 届くまで nb__main_loop_step() を回す（一定回数や時間で諦める仕組みもあると安全）    

start_time = time.time()
while not received:                     # 返事が届いたら抜ける
    if time.time() - start_time > 10:   # 10秒待っても届かなければ諦める
        print("Timeout: no reply")
        break
    lib.nb__main_loop_step()


