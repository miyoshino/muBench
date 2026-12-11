/*
 * NetBlocks の「ID（32bit）→ MAC（48bit）」の変換を、この表で行う。
 *
 * 表の中身は Python（nb.py）が起動時に nb__add_route() で登録する。
 * どの ID にどの MAC を対応させるか（規則で計算する・Kubernetes から引く など）は
 * Python 側で決めるので、C 側は「登録された表を引くだけ」にしてある。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "This MAC representation requires a little-endian host"
#endif

/* 生成コードの接続数の上限（gen_headers.h の active_connections[512]）と同じだけ持てるようにする */
#define MAX_ROUTES 512

static unsigned int route_ids[MAX_ROUTES];
static unsigned long long route_macs[MAX_ROUTES];
static int route_count = 0;

/* 表に1件登録する（同じ ID なら上書き）。mac は6バイト（例 02:00:c0:00:02:01）。 */
void nb__add_route(unsigned int global_id, const unsigned char *mac)
{
    /* 生成コードが MAC の6バイトを同じ順序で書き出せるよう、そのまま詰める */
    unsigned long long mac_id = 0;
    memcpy(&mac_id, mac, 6);

    for (int i = 0; i < route_count; i++) {
        if (route_ids[i] == global_id) {
            route_macs[i] = mac_id;
            return;
        }
    }
    if (route_count == MAX_ROUTES) {
        fprintf(stderr, "Too many routes (max %d)\n", MAX_ROUTES);
        exit(1);
    }
    route_ids[route_count] = global_id;
    route_macs[route_count] = mac_id;
    route_count++;
}

/* リンク時の --wrap で、NetBlocks からの呼び出しをこの関数に向ける。
 * 32bit の ID を受け取り、48bit の MAC を返す。
 *   1. nb__add_route で登録されていれば、その MAC（テスト用に、決まった MAC を使いたいとき）
 *   2. なければ、ID から計算した MAC：02:00 ＋ ID の4バイト（nb.py の id_mac と同じ規則）
 * 2 があるので、RPC モジュールが知らない相手からの要求を受け付けたときも、相手の MAC がわかる。 */
unsigned long long __wrap_nb__routing_table_lookup_from_global(
    unsigned int global_id, void *entries, int entry_count)
{
    /* NetBlocks 本体の表は使わない */
    (void)entries;
    (void)entry_count;

    for (int i = 0; i < route_count; i++) {
        if (route_ids[i] == global_id) {
            return route_macs[i];
        }
    }

    /* ID 0 は「相手を指定しない」（待ち受けの接続）。NetBlocks は相手の MAC が 0 かどうかで見分けるので、0 を返す */
    if (global_id == 0) {
        return 0;
    }

    /* 例: ID 0x0A01FBB2 → 02:00:0a:01:fb:b2 */
    unsigned char mac[6] = {0x02, 0x00,
                            (global_id >> 24) & 0xff, (global_id >> 16) & 0xff,
                            (global_id >> 8) & 0xff, global_id & 0xff};
    unsigned long long mac_id = 0;
    memcpy(&mac_id, mac, 6);   /* 生成コードが MAC の6バイトを同じ順序で書き出せるよう、そのまま詰める */
    return mac_id;
}
