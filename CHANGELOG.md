# Changelog

## 未公開

- 設定の「翻訳元」で、TinyHonyakuRouter・MTranServer の翻訳元の言語を選べるようにした（初期値は「自動」）。自動判定を誤る説明を正しく訳すため。
- TinyHonyakuRouter の導入（設定の「TinyHonyakuRouter を導入／起動」）を、Windows 版（exe）を入れる形に変えた。Node.js と Bergamot を取得しなくなり、導入後は約 7 MB（以前は約 95 MB）。起動は `TinyHonyakuRouter.exe`、ログイン時の自動起動は初めて導入したときに exe が登録する（解除した後は登録し直さない）。
- 導入済みの判定は `app\TinyHonyakuRouter.exe` があるかどうかで行う（「導入」と「起動」の切り替え）。
- プレビューの譜面説明の下のボタンを「THRを導入」「THRを起動」「THRのモデルを準備」と短くした（「TinyHonyakuRouter を導入」が欄からはみ出していたため）。正式名はツールチップに出す。
