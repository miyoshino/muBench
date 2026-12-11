/* NetBlocksの送受信フックを、指定したmacvlanのRaw Socketにつなぐ。 */
#include "network.h"
#include "metadata.h"

#include <errno.h>
#include <linux/if_packet.h>
#include <net/if.h>
#include <stdint.h>
#include <sys/socket.h>
#include <unistd.h>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "This example requires a little-endian host"
#endif

#define MAX_FRAME 1024
#define MAX_HEADROOM 128

static int network_socket = -1;
static char send_buffer[MAX_FRAME + MAX_HEADROOM];
static char receive_buffer[MAX_FRAME + MAX_HEADROOM + 8];

/* 上流ランタイムが要求するシンボル。 */
char nb__reuse_mtu_buffer[MAX_FRAME];

static void fail(const char *operation)
{
    perror(operation);
    exit(1);
}

void nb__linux_runtime_init(const char *interface_name)
{
    unsigned int interface_index = if_nametoindex(interface_name);
    if (interface_index == 0) {
        fail("if_nametoindex");
    }

    /* 生成プロトコルのEtherTypeだけを受信する。 */
    network_socket = socket(AF_PACKET, SOCK_RAW | SOCK_NONBLOCK, htons(0x88b5));
    if (network_socket < 0) {
        fail("socket");
    }

    struct sockaddr_ll address = {0};
    address.sll_family = AF_PACKET;
    address.sll_protocol = htons(0x88b5);
    address.sll_ifindex = interface_index;
    if (bind(network_socket, (struct sockaddr *)&address, sizeof(address)) < 0) {
        fail("bind");
    }
}

void nb__linux_runtime_deinit(void)
{
    close(network_socket);
}

char *nb__poll_packet(int *size, int headroom)
{
    *size = 0;
    if (headroom < 0 || headroom > MAX_HEADROOM) {
        errno = EINVAL;
        fail("headroom");
    }

    /* 先頭のheadroomは生成コードの作業領域。フレームはその後ろに置く。 */
    int length = recv(network_socket, receive_buffer + headroom, MAX_FRAME, MSG_TRUNC);
    if (length < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) {
            return NULL;
        }
        fail("recv");
    }
    if (length < PP_HEADER_SIZE || length > MAX_FRAME) {
        return NULL;
    }

#ifdef PP_LENGTH_OFFSET
    /* 宣言された長さを確認し、Ethernetの末尾paddingは読み込まない。
     * PP_LENGTH_OFFSET は「全体の長さ」が32bitの欄である schedule でだけ定義される
     * （schedules/common.h の write_metadata）。 */
    uint32_t frame_length;
    memcpy(&frame_length, receive_buffer + headroom + PP_LENGTH_OFFSET, sizeof(frame_length));
    if (frame_length < PP_HEADER_SIZE || frame_length > (unsigned int)length) {
        return NULL;
    }
    *size = (int)frame_length;
#else
    /* 長さの欄が32bitでない schedule（udp-like、shrunk）では確認を省く。
     * 生成コードがヘッダから長さを読むので、paddingがあっても動作は変わらない。 */
    *size = length;
#endif
    return receive_buffer;
}

int nb__send_packet(char *frame, int length)
{
    if (length < PP_HEADER_SIZE || length > MAX_FRAME) {
        errno = EMSGSIZE;
        fail("send length");
    }
    int sent = send(network_socket, frame, length, 0);
    if (sent != length) {
        fail("send");
    }
    return sent;
}

/* 再送なし・1回の通信なので、送受信とも固定バッファで足りる。 */
char *nb__request_send_buffer(void)
{
    memset(send_buffer, 0, sizeof(send_buffer));
    return send_buffer;
}

void *nb__return_send_buffer(char *buffer)
{
    (void)buffer;
    return NULL;
}
