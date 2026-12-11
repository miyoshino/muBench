/*
 * schedules/*.cpp が共通で使う、この実験（Kubernetesのmacvlan）向けの追加部品。
 *
 * 元にした PLDI アーティファクト（BuildIt-lang/net-blocks-pldi24-artifacts）の
 * schedule は、dummy0 や直結ケーブルで動かす前提になっている。
 * macvlan の Pod 間で nb_app を動かすために、次の2つを足している。
 *
 *   1. ExperimentalEtherType : Ethernetヘッダの EtherType 欄に 0x88b5 を書く部品。
 *      nb_app/linux_runtime.c はこの値のフレームだけを受信する。
 *   2. write_metadata()      : ヘッダ長などを metadata.h に書き出す。
 *      nb_app/linux_runtime.c が受信フレームの長さを検査するときに使う。
 *
 * 各 schedule では、この追加部分に「[macvlan用]」と印を付けている。
 *
 * schedules/*.cpp の設定部分は次のリポジトリの schedules/ を元にしている。
 *   https://github.com/BuildIt-lang/net-blocks-pldi24-artifacts
 *   MIT License, Copyright (c) 2022 MIT CSAIL COMMIT members and other contributors.
 */
#ifndef PING_PONG_SCHEDULE_COMMON_H
#define PING_PONG_SCHEDULE_COMMON_H

#include "core/impls.h"

#include <arpa/inet.h>
#include <fstream>
#include <string>

/* IEEEが実験用に予約しているEtherType。IPv4(0x0800)などと衝突しない。 */
#define PP_ETHERTYPE 0x88b5

namespace net_blocks {

/*
 * ETH_COMPAT を指定すると、NetBlocks はヘッダに EtherType 欄を作り IPv4 の値を入れる。
 * この部品は送信時にその欄を実験用の値で上書きする。
 * 登録順は identifier の後・checksum の前（チェックサムの計算前に書き換えるため）。
 */
class ExperimentalEtherType : public module {
public:
    void init_module() override
    {
        framework::instance.register_module(this);
    }

    const char *get_module_name() override
    {
        return "ExperimentalEtherType";
    }

    hook_status hook_send(builder::dyn_var<connection_t *>, packet_t packet,
                          builder::dyn_var<char *>, builder::dyn_var<unsigned int>,
                          builder::dyn_var<int *>) override
    {
        /* dyn_var への代入は、生成されるCコードの「フィールドへの書き込み」になる。 */
        net_packet["protocol_identifier"]->set_integer(packet, htons(PP_ETHERTYPE));
        return hook_status::HOOK_CONTINUE;
    }
};

/* フィールドの位置（bit単位・内部作業領域込み）を、フレーム先頭からのバイト数に直す。 */
static inline int wire_offset_of(const std::string &field_name)
{
    return net_packet[field_name]->get_offset() / 8 - get_headroom();
}

/*
 * 「全体の長さ」欄（total_len）が、バイト境界から始まる32bitの欄として存在するか。
 * udp-like（UDP互換）は代わりに ip_total_len を使うので存在しない。
 * shrunk は欄を16bitに縮めるので、32bitとしては読めない。
 */
static inline bool has_plain_total_len(void)
{
    auto found = net_packet.m_members_map.find("total_len");
    if (found == net_packet.m_members_map.end() || found->second == nullptr) {
        return false;
    }
    return found->second->get_size() == 32 && found->second->get_offset() % 8 == 0;
}

/*
 * fix_layout() の後に呼ぶ。nb_app が使う定数を metadata.h に書き出す。
 *   PP_HEADER_SIZE   : ヘッダ全体のバイト数（= データの開始位置）
 *   PP_LENGTH_OFFSET : 「全体の長さ」欄の位置。32bitの欄があるときだけ出力する。
 *                      linux_runtime.c は、これがあるときだけ受信フレームの長さを確認する。
 *                      （長さそのものは生成コードがヘッダから読むので、なくても動く）
 */
static inline bool write_metadata(const char *path, const char *schedule_name)
{
    std::ofstream output(path);
    output << "#pragma once\n";
    output << "#define PP_SCHEDULE \"" << schedule_name << "\"\n";
    output << "#define PP_HEADER_SIZE " << wire_offset_of("payload") << "\n";
    if (has_plain_total_len()) {
        output << "#define PP_LENGTH_OFFSET " << wire_offset_of("total_len") << "\n";
    }
    return static_cast<bool>(output);
}

} // namespace net_blocks

#endif
