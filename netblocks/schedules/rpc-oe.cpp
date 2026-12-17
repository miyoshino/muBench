/*
 * rpc-oe（RPC over Ethernet）: µBench のサービス間通信用。udp-oe に RPC モジュールを足したもの。
 *
 * net-blocks の feature/mubench-rpc ブランチの RPC モジュール（src/modules/rpc_module.cpp）を使う。
 * 生成されるスタックは、次の API を持つ（runtime/nb_runtime.h）:
 *   nb__rpc_call(接続, メソッド番号, 中身, 長さ, 返事を受け取る関数, 利用者データ)
 *   nb__rpc_register(メソッド番号, 要求を受け取る関数)
 *   nb__rpc_respond(接続, req_id, 中身, 長さ) / nb__rpc_respond_error(接続, req_id, 状態)
 * ヘッダに要求の番号（rpc_req_id）・メソッドの番号・種類（要求/返事/エラー）が入るので、
 * 返事の取り違えがなく、同時に複数の呼び出しができる。
 *
 * udp-oe からの違い:
 *   - RPC モジュールを ON。信頼性は rpc_none（再送しない。時間切れは nb.py で扱う）。
 *     同じノードの macvlan 同士では、フレームが失われることはほぼない。
 *   - routing は OFF（udp-oe と同じ）。相手は MAC だけで特定する。
 *     知らない相手からの要求を受け付ける（accept）ときは、ヘッダの送り元 MAC を
 *     そのまま相手の ID として nb__establish に渡す（ID は 64bit で、MAC がそのまま入る）。
 *     同じ L2（macvlan、同じスイッチ）の中だけで使うので、IP に当たる層は要らない。
 *   - RPC モジュールの前提として、inorder は no_inorder、reliable は OFF（udp-oe と同じ）。
 */
#include "common.h"

using namespace net_blocks;

int main(int argc, char *argv[])
{
    if (argc < 4) {
        std::cerr << "Usage: " << argv[0] << " <gen header file> <gen src file> <metadata file>\n";
        return -1;
    }
    interface_module::instance.init_module();

    /* [macvlan用] Ethernet互換のヘッダにする（EtherType欄を作る）。 */
    framework::instance.compat_level = compat_level_t::ETH_COMPAT;

    /* ---- 各機能の設定 ---- */
    identifier_module::instance.configFlowIdentifier(identifier_module::flow_identifier_t::src_dst_identifier);
    routing_module::instance.configDisableRouting();                   /* 相手は MAC で特定する（ID 欄は載せない） */
    inorder_module::instance.configInorderStrategy(inorder_module::no_inorder);
    reliable_module::instance.configDisableReliability();
    checksum_module::instance.configDisableChecksum();
    signaling_module::instance.configDisableSignaling();               /* 最初の RPC から、あいさつなしで送る */
    rpc_module::instance.configEnableRPC();
    rpc_module::instance.configReliability(rpc_module::rpc_none);

    /* ---- 部品の登録（この順に送信処理、逆順に受信処理が組み立てられる） ---- */
    ExperimentalEtherType ether_type; /* [macvlan用] main の終わりまで生存させる */
    payload_module::instance.init_module();
    rpc_module::instance.init_module();                                /* payload の次（rpc.cpp と同じ位置） */
    signaling_module::instance.init_module();
    inorder_module::instance.init_module();
    reliable_module::instance.init_module();
    identifier_module::instance.init_module();
    signaling_module_after::instance.init_module();
    routing_module::instance.init_module();
    ether_type.init_module(); /* [macvlan用] */
    checksum_module::instance.init_module();
    network_module::instance.init_module();

    /* ---- ヘッダの並びを確定して出力 ---- */
    net_packet.fix_layout();
    net_packet.print_layout(std::cout);
    if (!write_metadata(argv[3], "rpc-oe")) { /* [macvlan用] */
        return 1;
    }
    run_nb_pipeline(argv[1], argv[2]);
    return 0;
}
