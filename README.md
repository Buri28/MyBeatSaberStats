# <img width="40" height="40" alt="Image" src="https://github.com/user-attachments/assets/84b569b4-aff1-4a67-8f48-b1d2859e9474" /> MyBeatSaberStats

Beat Saber の SteamIdに紐づく Statsをデスクトップから閲覧するための Python + PySide6 アプリです。  

現状は、ほぼAI生成であまりソースコードの確認ができていません。   
まだ動作があやしい部分があるかと思いますので  
おかしな点がありましたらXなどで教えていただけると助かります。  

## Stats
<img width="70%" height="70%" alt="Image" src="https://github.com/user-attachments/assets/8f94d241-ac93-475d-9130-d9bc9db834b7" />

Take Snapshotで取得した最新のスナップショットを表示します。(※1)  

<sup>$\color{green}{\text{※1 デフォルトでは前回取得時からの差分を取得、ランクマップが増えた場合は前回取得時の60日前のマップから再取得します。}}$</sup>    
<sup>$\color{red}{\text{うまくランクが反映されない場合は、Score Fetch ModeでFetch ALLをチェックしてスナップショットを取得してください。}}$</sup>  

| 機能       | 概要                     | 
|------------|--------------------------|
| Take Snapshot | 現在のスナップショットを取得します。  | 
| Snapshot Compare | 取得したスナップショットを比較します。         | 
| Snapshot Graph | スナップショットの各項目をグラフ表示します。         | 
| Dark / Light | ダークモードとライトモードを切り替えます。        | 
| Update | プログラムをアップデートします。(動作確認できてないので動くかわかりません)        | 

## スナップショット比較
<img width="70%" height="70%" alt="Image" src="https://github.com/user-attachments/assets/4070f851-cccd-4578-bdc5-64ff91943323" />

取得したスナップショットを比較します。  

## グラフ
<img width="70%" height="70%" alt="Image" src="https://github.com/user-attachments/assets/b4c687e7-e980-4a5f-bc8c-8e60d9220d3b" />

指定した期間のスナップショットを項目ごとにグラフ表示します。  
※まだ、あまり作りこんでいません


## 譜面説明の翻訳

未設定時の翻訳エンジンは TinyHonyakuRouter です。英語と日本語の譜面説明に対応します。起動済みならローカル API（`http://127.0.0.1:8766`）を利用します。停止中は翻訳画面または設定から TinyHonyakuRouter の起動・導入を選べます。Windows の Python 3 ランチャーと Tk が必要です。

両アプリの導入先は `%LOCALAPPDATA%\TinyHonyakuRouter\app` です。本体の取得元と ZIP 容量を確認して承認すると、SHA-256 を照合して起動します。公開リリースを取得できない場合は、確認画面でローカルの検証済み `TinyHonyakuRouter-0.1.0.zip`（38,017 バイト）を選べます。事前に `TINYHONYAKUROUTER_RELEASE_ZIP` にそのフルパスを指定する方法もあります。キャンセル後は設定から再開できます。

翻訳先に対応するモデルがなく、ローカル Ollama が起動済みの場合は、別の確認画面に `translategemma:4b` の配布元と見込み容量（約 3.3 GB）が表示されます。キャンセルするとモデルは取得しません。以前の「Managed MTranServer」設定は廃止されたため、保存済みの設定は TinyHonyakuRouter に移行します（本体やモデルは自動では取得しません。導入済みの MTranServer・Node.js・モデルファイルも削除しません）。

既に MTranServer を運用している場合は「MTranServer」で接続先とトークンを指定します。モデルの取得は接続先が管理します。

翻訳元の言語は初期値の「自動」で判定します。判定を誤る譜面説明があるときは、設定の「翻訳元」で言語を選びます。TinyHonyakuRouter で選べるのは英語・日本語・中国語（中国語は翻訳先が日本語のときだけ使い、それ以外は自動判定）、MTranServer では翻訳先と同じ一覧の言語です。

### Ollama

Ollama を選んだ場合は、説明に合わせて「Ollama の翻訳元」を選んでください。初期値は英語です。

Ollama は [公式ダウンロードページ](https://ollama.com/download)から導入し、Windows の Ollama アプリを起動するか、`ollama serve` を実行します。接続先の初期値は `http://127.0.0.1:11434` です。MapMemo と同じローカルの Ollama と `translategemma:4b` を使えます。

モデルが未導入の場合は、モデル名、[取得元](https://ollama.com/library/translategemma:4b)、見込み容量（約 3.3 GB）が表示されます。「ダウンロード」で取得し、モデルが利用可能になると翻訳します。キャンセルやエラー時は原文を表示し、「再試行」でやり直せます。

