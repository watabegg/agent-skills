# 文書の執筆

人間が読む最終文書は Codex・Claude から `agy-writer` skill を使う。Gemini が一段階で執筆し、依頼元が原資料と意味を照合して、必要な箇所だけ修正する。

```sh
agent-write-ja chapters --language ja --packet packet.md --out draft.md
```

長文を分割する場合は `--plan chapters.json` を加える。直接対話する場合は `agy-writer` で起動する。管理元は `~/agent-skills/skills/agy-writer`。配置の更新は管理元の `references/setup.md` を参照する。
