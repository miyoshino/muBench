# µBench の NetBlocks 版イメージ。
# REST 版のイメージに、NetBlocks 対応したファイルを上書き・追加するだけ。
#
# 作り方（muBench/ で実行。最後の "." = muBench/ がビルドの材料置き場）:
#   make -C netblocks                                     # 先に libnb.so を作る
#   docker build -f netblocks/Dockerfile -t mubench-nb:v6 .
#   docker save mubench-nb:v6 | microk8s ctr image import -   # MicroK8s に取り込む（sudo が必要な場合あり）
FROM mubench-rest:phase03-metrics-v1

# µBench 本体：NetBlocks の分岐を足した2ファイルで上書きする
COPY ServiceCell/CellController-mp.py ServiceCell/ExternalServiceExecutor.py /app/

# NetBlocks：Python の包み（nb.py）と、make で作ったライブラリ（libnb.so）
# CellController は NB_DIR/nb.py と NB_DIR/build/libnb.so を読む
COPY netblocks/nb.py netblocks/set_mac.py /netblocks/
COPY netblocks/build/libnb.so /netblocks/build/
ENV NB_DIR=/netblocks
