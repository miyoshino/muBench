# libnb.so（nb.py が読み込む NetBlocks のライブラリ）を作る。
#
# 使い方（muBench/netblocks で）:
#   make          → build/libnb.so を作る（初回は BuildIt と NetBlocks 本体のビルドで数分かかる）
#   make clean    → build/ を消す
#
# 流れ（ping-pong/build-all.sh と同じ）:
#   1. BuildIt（NetBlocks が使う C++ のライブラリ）
#   2. NetBlocks 本体（libnet_blocks.a）
#   3. 生成器 gen = schedules/udp-oe.cpp を 1・2 と一緒にコンパイルしたもの
#   4. gen を実行 → プロトコルの C コード（nb_simple.c など）が出てくる
#   5. 生成された C ＋ runtime/ の C → libnb.so
#
# 出力はすべて build/ の中（Git 対象外）。

NETBLOCKS := $(abspath ../net-blocks)
BUILD     := $(abspath build)
SCHEDULE  ?= rpc-oe
GEN_DIR   := $(BUILD)/schedules/$(SCHEDULE)
JOBS      ?= $(shell nproc)

# g++ 15 以降（Ubuntu 26.04 など）は、他のヘッダから <cstdint> を自動で読み込まなくなった。
# BuildIt・NetBlocks は uint32_t などを <cstdint> なしで使っているので、全ての C++ のコンパイルで
# 先に読み込ませる（古い g++ でも害はない）。BuildIt・NetBlocks の Makefile にも CXX="..." で渡す
CXX += -include cstdint

BUILDIT_LIB   := $(BUILD)/buildit/libbuildit.a
NETBLOCKS_LIB := $(BUILD)/net-blocks/libnet_blocks.a

# libnb.so に入れる C ファイル
RUNTIME_SRC := runtime/linux_runtime.c runtime/routing.c \
               $(GEN_DIR)/nb_simple.c \
               $(NETBLOCKS)/runtime/nb_runtime.c $(NETBLOCKS)/runtime/nb_timer.c

.PHONY: all clean FORCE
all: $(BUILD)/libnb.so

# 1. BuildIt。出力先を build/ に向け、submodule の中を汚さない
$(BUILDIT_LIB):
	$(MAKE) -C $(NETBLOCKS)/buildit -j$(JOBS) CXX="$(CXX)" BUILD_DIR=$(BUILD)/buildit $@

# 2. NetBlocks 本体（submodule の net-blocks、feature/mubench ブランチ）
#    FORCE：毎回 net-blocks の Makefile に任せる。net-blocks のソースを直したときだけ作り直される
#    （変わっていなければ libnet_blocks.a の時刻は変わらないので、3 以降も作り直されない）
$(NETBLOCKS_LIB): $(BUILDIT_LIB) FORCE
	$(MAKE) -C $(NETBLOCKS) -j$(JOBS) CXX="$(CXX)" \
	    BUILD_DIR=$(BUILD)/net-blocks \
	    SCRATCH_DIR=$(BUILD)/net-blocks/scratch \
	    BUILDIT_LIBRARY_PATH=$(BUILD)/buildit $@

# 3. 生成器（$< = 最初の材料 = schedule の .cpp、$@ = 作るもの = gen）
$(GEN_DIR)/gen: schedules/$(SCHEDULE).cpp schedules/common.h $(NETBLOCKS_LIB)
	mkdir -p $(GEN_DIR)
	$(CXX) -std=c++11 -O3 -o $@ $< \
	    -I$(NETBLOCKS)/include -I$(NETBLOCKS)/buildit/include \
	    $(NETBLOCKS_LIB) $(BUILDIT_LIB) -ldl

# 4. 生成器を実行。nb_simple.c・gen_headers.h・metadata.h を書き出し、
#    画面出力（ヘッダの並び）を proto.txt に残す。proto.txt を「生成済み」の印に使う
$(GEN_DIR)/proto.txt: $(GEN_DIR)/gen
	$< $(GEN_DIR)/gen_headers.h $(GEN_DIR)/nb_simple.c $(GEN_DIR)/metadata.h > $@

# 5. libnb.so（-shared -fPIC：Python から読み込める共有ライブラリにする）
#    --wrap：ID → MAC の変換だけを runtime/routing.c の関数に差し替える
$(BUILD)/libnb.so: $(GEN_DIR)/proto.txt runtime/linux_runtime.c runtime/routing.c runtime/network.h
	$(CC) -O2 -std=gnu11 -fno-strict-aliasing -shared -fPIC \
	    -Iruntime -I$(NETBLOCKS)/runtime -I$(GEN_DIR) \
	    $(RUNTIME_SRC) -Wl,--wrap=nb__routing_table_lookup_from_global -o $@

clean:
	rm -rf $(BUILD)
