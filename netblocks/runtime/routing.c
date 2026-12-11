#include "network.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "This MAC representation requires a little-endian host"
#endif

/* deploy/udp-networks.yamlで指定した、比較用Podのnet1のMAC。 */
static const unsigned char sender_mac[6] = {0x02, 0x00, 0x00, 0x31, 0x00, 0x00};
static const unsigned char receiver_mac[6] = {0x02, 0x00, 0x00, 0x32, 0x00, 0x00};

/* リンク時の--wrapで、NetBlocksからの呼び出しをこの関数に向ける。
 * 32ビットのIPv4 IDを受け取り、対応する48ビットのMACを返す。 */
unsigned long long __wrap_nb__routing_table_lookup_from_global(
    unsigned int global_id, struct routing_table_entry *entries, int entry_count)
{
    /* この実装では、上流のテーブルは使わず2件だけを対応させる。 */
    (void)entries;
    (void)entry_count;

    const unsigned char *mac;
    switch (global_id) {
    case SENDER_ID:
        mac = sender_mac;
        break;
    case RECEIVER_ID:
        mac = receiver_mac;
        break;
    default:
        fprintf(stderr, "Unknown host ID: 0x%08x\n", global_id);
        exit(1);
    }

    /* 生成コードがMACの6バイトを同じ順序で書き出せるよう格納する。 */
    unsigned long long mac_id = 0;
    memcpy(&mac_id, mac, 6);
    return mac_id;
}
