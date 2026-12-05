# <img width="40" height="40" alt="" src="./resources/app_icon.png" /> MyBeatSaberStats v1.0.0

Beat Saber の SteamID64 に紐づく Stats をデスクトップから閲覧するための Python + PySide6 アプリです。
ScoreSaber・BeatLeader・AccSaber の統計を保存し、スナップショットの比較やグラフで上達の推移を確認できます。プレイリストから譜面を探したり、ダウンロードやメモの編集をしたりできます。

## Stats

<img width="70%" alt="Stats の画面例（旧バージョン）" src="https://github.com/user-attachments/assets/8f94d241-ac93-475d-9130-d9bc9db834b7" />

Take Snapshot で取得した最新のスナップショットを表示します。対象アカウントの記録がこの PC の Steam にあれば、Beat Saber の累計プレイ時間も保存して表示します。

| 機能 | 概要 |
| --- | --- |
| Take Snapshot | 現在の統計を取得してスナップショットに保存します。 |
| Snapshot Compare | 保存したスナップショットを比較します。 |
| Snapshot Graph | 保存したスナップショットから、項目ごとの推移をグラフに表示します。 |
| テーマ・言語 | ライト・ダークなどのテーマを切り替えられます。v1.0.0 ではクリスタルダークを追加し、設定画面やツールチップの表示言語を日本語・英語から選べます。 |
| Update | 公開されたバージョンを選んで更新できます。選択した版の GitHub リリースページも開けます。 |

## スナップショット比較

<img width="70%" alt="スナップショット比較の画面例（旧バージョン）" src="https://github.com/user-attachments/assets/4070f851-cccd-4578-bdc5-64ff91943323" />

PP やランキングなどの変化を確認できます。Steam の累計プレイ時間も比較でき、値が保存されていないスナップショットでは「-」を表示します。

## グラフ

<img width="70%" alt="グラフの画面例（旧バージョン）" src="https://github.com/user-attachments/assets/b4c687e7-e980-4a5f-bc8c-8e60d9220d3b" />

指定した期間のスナップショットを項目ごとにグラフ表示します。v1.0.0 では BeatLeader の Acc PP・Tech PP・Pass PP や、★別の統計指標を追加しました。

## プレイリスト

- 譜面を検索・絞り込みし、プレイリストを書き出せます。
- BeatSaver から譜面をダウンロードできます。インストール済みの譜面に新しい版があれば、ダウンロードアイコンから更新できます。
- MapMemo の譜面メモを閲覧・編集し、メモを検索や並べ替えに使えます。ゲーム内の入力欄は最大 5 行です。5 行を超えるメモを Stats で保存するときは警告を表示します。

### 譜面説明の翻訳

プレビューの譜面説明を自動翻訳したり、選択した文章を右クリックメニューの「Translate with MTranServer」で翻訳したりできます。この 2 つの機能には、別途 [MTranServer（公式 GitHub）](https://github.com/xxnuo/MTranServer) の導入と起動が必要です。

アプリの「設定」→「翻訳（MTranServer）」でサーバー URL（既定は `http://127.0.0.1:8989`）と翻訳先を確認してください。サーバーに API トークンを設定した場合は、同じ設定画面に入力します。プレイリストのプレビューで「MTran」をオンにすると翻訳を使えます。

## 対応環境

- Windows 64 ビット。フル版には実行に必要な Python が同梱されています。
- 統計の取得には SteamID64 とインターネット接続が必要です。
- 譜面のダウンロードや MapMemo の利用には、Beat Saber のフォルダを指定してください。

## 入手・導入

v1.0.0 の公開後に [GitHub Releases](https://github.com/Buri28/MyBeatSaberStats/releases) の v1.0.0 から、フル版 ZIP を入手できます。

1. ZIP をすべて展開し、展開した `MyBeatSaberStats` フォルダの `MyBeatSaberStats.exe` を起動します。
2. 初回起動時に表示される画面で、Beat Saber のフォルダを指定します。
3. 「Take Snapshot」（日本語表示では「スナップショット」）を開き、SteamID64 を指定して統計を取得します。

### 以前のバージョンから更新する場合

v1.0.0 の公開後、v0.5.1 以上をお使いの場合はアプリの「Update」を開き、v1.0.0 を選んで更新してください。v0.5.0 以前をお使いの場合は更新用 ZIP を展開し、`Update.exe` を既存の MyBeatSaberStats フォルダにコピーして実行してください。 [更新用 ZIP（v0.6.0）](https://github.com/Buri28/MyBeatSaberStats/releases/download/v0.6.0/MyBeatSaberStatsUpdater-0.6.0-01eac26.zip)

[従来の README](./README.md)
