# <img width="40" height="40" alt="" src="./resources/app_icon.png" /> MyBeatSaberStats

MyBeatSaberStats は、Beat Saber のランキング・PP・クリア率などをまとめて確認できる Windows アプリです。\
スナップショットを取得することでScoreSaber・BeatLeader・AccSaber の記録を保存し、過去の記録との比較やグラフを閲覧できます。\
(日本語と英語に対応)

## 統計 (Stats)

![BuriTatsuta の統計画面（クリスタルライト）](docs/images/v1.0.0/stats-crystal-light.png)

「スナップショット」で取得・保存した最新の統計を表示します。\
対象アカウントの記録がローカル PC の Steam にあれば、Beat Saber のトータルプレイ時間も保存して表示します。

| 機能 | 概要 |
| --- | --- |
| Take Snapshot | 現在の統計を取得してスナップショットに保存します。 |
| Snapshot Compare | 保存したスナップショットを比較します。 |
| Snapshot Graph | 保存したスナップショットから、項目ごとの推移をグラフに表示します。 |
| テーマ・言語 | v1.0.0 で追加したクリスタルダークなどのテーマに切り替えられ、設定画面やツールチップの表示言語を日本語・英語から選べます。 |
| Update | 公開されたバージョンを選んで更新や、選択したバージョンの GitHub リリースページを開いて確認ができます。 |

### テーマの切り替え

![BuriTatsuta の統計画面（クリスタルダーク）](docs/images/v1.0.0/stats-crystal-dark.png)

## スナップショット比較

![BuriTatsuta のスナップショット比較](docs/images/v1.0.0/compare-crystal-light.png)

PP やランキングなどの変化を確認できます。\
Steam のトータルプレイ時間も比較でき、値が保存されていないスナップショットでは「-」を表示します。

## グラフ

![BuriTatsuta の PP・AP・プレイ回数の推移](docs/images/v1.0.0/graph-crystal-light.png)

指定した期間のスナップショットを項目ごとにグラフ表示します。\
v1.0.0 では BeatLeader の Acc PP・Tech PP・Pass PP や、★別の統計指標を追加しました。

## プレイリストとマップ

### プレイリスト

メイン画面の「プレイリスト」は、保存した記録から譜面を絞り込む「スナップショット」タブを開きます。

![保存した記録から譜面を絞り込むプレイリスト画面](docs/images/v1.0.0/playlist-crystal-light.png)

### マップ

「マップ」は、BeatSaver で新着譜面や曲名などから譜面を探す「マップ」タブを開きます。\
「マップ」タブでは検索条件を指定し、「検索」を押すと結果が表示されます。

![マップタブに表示した譜面の検索結果の例](docs/images/v1.0.0/maps-crystal-light.png)

- 一覧の譜面を絞り込み、プレイリストを書き出せます。
- BeatSaver から譜面をダウンロードできます。\
  インストール済みの譜面に新しい版があれば、ダウンロードアイコンから更新できます。

### 譜面説明の自動翻訳

既定の翻訳エンジンは、自作の翻訳ツール TinyHonyakuRouter (THR) になっています。\
プレイリストのプレビューで THR をオンにすると、譜面説明をローカルPCで自動翻訳します。\
説明の一部を読みたいときは、文章を選択して右クリックメニューから翻訳できます。

![THR をオンにしたプレビューに日本語の訳文を表示した例](docs/images/v1.0.0/translation-crystal-light.png)

THR が未導入の状態で翻訳をオンにすると、譜面説明の下に「自動翻訳(THR)を導入」が表示されます。\
「自動翻訳(THR)を導入」からインストールして翻訳できます。

![THR が未導入のプレビューに表示される「自動翻訳(THR)を導入」ボタン](docs/images/v1.0.0/translation-install-crystal-light.png)

【TinyHonyakuRouter】
- 導入済みで停止しているときは「THRを起動」から起動できます。  
- 翻訳に必要なモデルがないときは「THRのモデルを準備」からダウンロードができます。

【他の翻訳アプリ】
- 「設定」で翻訳先を変更できます。MTranServer や Ollama が導入済の場合、切り替えることができます。
- MTranServer の既定の接続先は `http://127.0.0.1:8989` で、モデルの取得は接続先のサーバーが管理します。
- 翻訳する文章は設定した接続先に送信され、接続に API トークンを使う場合はトークンも送信されます。

## 譜面メモ (MapMemo連携)

譜面一覧の「Memo」列の鉛筆アイコンから、MapMemo のメモを閲覧・編集できます。\
メモの内容で譜面の検索や、メモの有無で並べ替えができます。

![サンプル譜面のメモを編集する画面](docs/images/v1.0.0/memo-crystal-light.png)

ゲーム内の入力欄は最大 5 行です。\
5 行を超えるメモを MyBeatSaberStats で保存するときは警告を表示します。

## 対応環境

- Windows 64 ビットに対応しています。\
  フル版には実行に必要な Python が同梱されています。
- 統計の取得には SteamID とインターネット接続が必要です。\
  ここで使う SteamID は、Steam アカウントを識別する17桁の番号です。
- 譜面のダウンロードや MapMemo の利用には、Beat Saber のフォルダを指定してください。

## 入手・導入

 [GitHub Releases](https://github.com/Buri28/MyBeatSaberStats/releases) から、フル版 ZIP を入手できます。

1. ZIP を右クリック → プロパティ → セキュリティ「許可する」にチェック → 展開する 前 に行ってください。
ダウンロードしたファイルは、そのまま実行すると警告が出ます
2. ZIP をすべて展開し、展開した `MyBeatSaberStats` フォルダの `MyBeatSaberStats.exe` を起動します。
3. 初回起動時に表示される画面で、Beat Saber のフォルダを指定します。
4. 「スナップショット」（英語表示では「Snapshot」）を押し、SteamID を入力して統計を取得します。\
   ScoreSaber や BeatLeader のプロフィール URL に17桁の SteamID が含まれていれば、URL を貼り付けるだけで番号が入力されます。

### 以前のバージョンから更新する場合

v1.0.0 の公開後、v0.5.1 以上をお使いの場合はアプリの「Update」を開き、v1.0.0 を選んで更新してください。\
v0.5.0 以前をお使いの場合は更新用 ZIP を展開し、`Update.exe` を既存の MyBeatSaberStats フォルダにコピーして実行してください。\
[更新用 ZIP（v0.6.0）](https://github.com/Buri28/MyBeatSaberStats/releases/download/v0.6.0/MyBeatSaberStatsUpdater-0.6.0-01eac26.zip)
