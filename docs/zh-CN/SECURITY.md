# 安全与信息泄露的报告

Sumīre 是用于删除图像中所含信息的应用。对于本应删除的信息仍有残留的问题，会优先处理。

## 希望报告的内容

- 保存的图像中残留元数据或生成提示词（包括显示“元数据：无”的情况）
- 能够取出用马赛克、模糊或填充隐藏部分的原像素
- 用于恢复的记录、临时文件或设置文件中残留了意外的信息
- 未经确认就覆盖或删除了原图或现有文件
- 可以滥用右键启动等功能，打开或操作意外的文件
- 应用内更新使用了未签名或被篡改的文件，或连接到意外的位置

马赛克和模糊无法完全隐藏等已知限制，见[保存与隐私](SAVING_AND_PRIVACY.md)。

## 报告方法

请不要写在公开的 Issue 中。请通过 GitHub 仓库“Security”标签页中的“Report a vulnerability”非公开报告。如果是从发布网站获取的，请使用发布页面的联系方式。

以下信息会很有帮助：

- Sumīre 的版本（齿轮 → 信息）和操作系统
- 重现步骤，以及预期结果和实际结果
- 残留信息的类型（EXIF、PNG 文本、Stealth PNGInfo 等）

请不要附加私人图像或用于恢复的记录（`.sumire-index.sqlite3` 等）。请使用合成图像或可以公开的图像进行重现。

## 更新的签名

应用内更新（[应用内更新](UPDATES.md)）会先验证发布中附带的 `sumire-update.json` 的电子签名，然后才使用。

- 格式：OpenSSH 签名（`ssh-keygen -Y sign`，Ed25519，命名空间 `sumire-update`）。
- 密钥有 2 种。
  - 签名密钥：每次发布时对 `sumire-update.json` 签名。
  - 恢复密钥：平时不使用。更换或吊销签名密钥时，对密钥列表（`sumire-keys.json`，命名空间 `sumire-keys`）签名。
- 应用会将收到的密钥列表保存在设置文件夹中，不接受比它更旧的列表，也不接受用已吊销的密钥所做的签名。
- 公钥指纹（与 `ssh-keygen -l` 相同的格式）：

| 密钥 | 指纹 |
| --- | --- |
| 签名密钥 | `SHA256:RB7u44LG+kOY1EnNANLqpNNKT0+fq52Jl5iWdA8NlWM` |
| 恢复密钥 | `SHA256:ai+/ak/VMdq7XU4ZHxhrJixqlEz9tqtBXMW9qglzz+4` |

手动验证时，用源代码中的 `python -m scripts.update_manifest allowed-signers -o allowed_signers` 生成密钥列表，然后执行：

```
ssh-keygen -Y verify -f allowed_signers -I sumire-release -n sumire-update -s sumire-update.json.sig < sumire-update.json
```

接着确认 `sumire-update.json` 中的 `sha256` 与下载的 ZIP 的 SHA-256 是否相同。

密钥泄露或丢失时，会在发布说明和 README 中告知，并通过附带密钥列表的发布更换密钥。如发现签名密钥或 GitHub 账户被滥用，也请按上述方法报告。

## 对象版本

修复针对最新的发行版本进行。使用旧版本时，请确认最新版本中是否也会发生。
