"""
応答の大きさを固定する内部処理（NetBlocks との比較用）。
workmodel での使い方: "internal_service": {"fixed_loader": {"response_bytes": 500}}
"""

def fixed_loader(params):
    # 1. params から "response_bytes" を取り出す（なければ 500 などの既定値を使う）
    # 2. NetBlocks の上限を超えていないか確かめる（超えていたら例外を出す）
    # 3. その長さの文字列を作って返す
    response_bytes = params.get("response_bytes", 500)  # デフォルト値は 500
    if response_bytes > 1000:  # NetBlocks の上限を超えていないか確認
        raise ValueError(f"response_bytes {response_bytes} exceeds the max (1024 bytes)")
    return 'A' * response_bytes  # 'A' を response_bytes 個連結した文字列を返す
