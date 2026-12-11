#ifndef SIMPLE_NETWORK_H
#define SIMPLE_NETWORK_H

#include "nb_runtime.h"

/* アプリが送受信するデータの上限。プロトコルのヘッダーは含まない。 */
#define MAX_MESSAGE_BYTES 512

/* 現在のPodのIPv4アドレスを識別用IDに使う。IPパケットは生成しない。
 * 数値は各オクテットを上位から並べたもの。Pod再作成時はIPを確認する。 */
#define SENDER_ID   0xc0000201u /* 192.0.2.1（比較用Podのnet1） */
#define RECEIVER_ID 0xc0000202u /* 192.0.2.2（比較用Podのnet1） */

void nb__linux_runtime_init(const char *interface_name);
void nb__linux_runtime_deinit(void);

#endif
