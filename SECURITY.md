# セキュリティと情報漏えいの報告

Sumīreは、画像に含まれる情報を消すためのアプリです。消したはずの情報が残る不具合は、最優先で対応します。

## 報告してほしいこと

- 保存した画像にメタデータや生成プロンプトが残っている（「メタデータ：無し」と表示された場合も含む）
- モザイク・ぼかし・塗りつぶしで隠した部分の元の画素を取り出せる
- 復元用の記録・一時ファイル・設定ファイルに、想定していない情報が残る
- 確認なしに元画像や既存のファイルを上書き・削除する
- 右クリック起動などを悪用して、意図しないファイルを開かせたり操作させたりできる
- アプリ内の更新で、署名のない・改ざんされたファイルが使われる、または意図しない場所へ通信する

モザイクやぼかしでは完全には隠せないことなど、既知の制限は[保存とプライバシー](docs/SAVING_AND_PRIVACY.md)にあります。

## 報告の方法

公開のIssueには書かないでください。GitHubリポジトリの「Security」タブの「Report a vulnerability」から、非公開で報告してください。配布サイトから入手した場合は、配布ページの問い合わせ先をお使いください。

次の情報があると助かります。

- Sumīreのバージョン（歯車 → 情報）とOS
- 再現の手順と、期待した結果・実際の結果
- 残っていた情報の種類（EXIF、PNGのテキスト、Stealth PNGInfoなど）

私的な画像や、復元用の記録（`.sumire-index.sqlite3` など）は添付しないでください。再現には、合成した画像や公開してよい画像を使ってください。

## 更新の署名

アプリ内の更新（[docs/UPDATES.md](docs/UPDATES.md)）は、リリースに付けた `sumire-update.json` の電子署名を確かめてから使います。

- 形式：OpenSSH の署名（`ssh-keygen -Y sign`、Ed25519、名前空間 `sumire-update`）。
- 鍵は2種類です。
  - 署名鍵：リリースごとに `sumire-update.json` に署名します。
  - 回復鍵：普段は使いません。署名鍵を替える・失効させるときに、鍵の一覧（`sumire-keys.json`、名前空間 `sumire-keys`）に署名します。
- アプリは、受け取った鍵の一覧を設定のフォルダーに残し、それより古い一覧や、失効した鍵による署名を受け付けません。
- 公開鍵の指紋（`ssh-keygen -l` と同じ形式）：

| 鍵 | 指紋 |
| --- | --- |
| 署名鍵 | `SHA256:RB7u44LG+kOY1EnNANLqpNNKT0+fq52Jl5iWdA8NlWM` |
| 回復鍵 | `SHA256:ai+/ak/VMdq7XU4ZHxhrJixqlEz9tqtBXMW9qglzz+4` |

手動で確かめるときは、ソースの `python -m scripts.update_manifest allowed-signers -o allowed_signers` で鍵の一覧を作り、次を実行します。

```
ssh-keygen -Y verify -f allowed_signers -I sumire-release -n sumire-update -s sumire-update.json.sig < sumire-update.json
```

続けて、`sumire-update.json` の `sha256` と、ダウンロードした ZIP の SHA-256 が同じか確かめます。

鍵が漏れた・なくなったときは、リリースノートと README でお知らせし、鍵の一覧を付けたリリースで鍵を替えます。署名鍵やGitHubアカウントの不正利用に気づいた場合も、上の方法で報告してください。

## 対象のバージョン

修正は最新の配布版に対して行います。古い版をお使いの場合は、最新版でも起きるか確かめてください。
