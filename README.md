# Duty Allocation

グループ内で当番やタスクを公平に割り当てるための Web システムです。現在は最小構成で、FastAPI、PostgreSQL、素の HTML/CSS/JS のフロントエンドを Docker Compose で起動します。

## 必要なもの

対応環境は Ubuntu / Debian、または WSL 上の Ubuntu です。

```bash
sudo apt update
sudo apt install -y git make curl unzip wget
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Docker:

- **Ubuntu / Debian:** [Docker Engine](https://docs.docker.com/engine/install/) を Compose プラグインと一緒にインストールします。
- **WSL:** Windows に [Docker Desktop](https://docs.docker.com/desktop/features/wsl/) をインストールし、使用する Ubuntu ディストリビューションの WSL 統合を有効にします。
  - Docker Desktop の **Settings > Resources > WSL integration** を開き、「Configure which WSL 2 distros you want to access Docker from.」の下にある **Enable integration with my default WSL distro** をオンにします。既定以外のディストリビューションを使う場合は、その下の一覧で該当するディストリビューションもオンにして、**Apply** を押してください。
  - `make up`、`make test`、`make reset` を実行する前に、Windows 側で Docker Desktop を起動しておいてください。起動していないと、WSL から `docker` コマンドが見つからない、または Docker に接続できないというエラーになります。

Linux のシェルで `docker compose version` が動くことを確認してください。

### sudo なしで Docker を使う

`make up` などは `docker` を sudo なしで実行します。`docker` に sudo が必要な状態だと、次のようなエラーで止まります。

```
permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock
```

Docker は `docker` グループに入っているユーザーだけが使えます。Ubuntu / Debian の Docker Engine でも、WSL の Docker Desktop でも、次の手順で自分を `docker` グループに加えます（最初の一回だけ sudo を使います）。

```bash
sudo groupadd -f docker
sudo usermod -aG docker $USER
```

グループの変更は、ログインし直すまで反映されません。

- **Ubuntu / Debian:** 一度ログアウトしてから、ログインし直します。
- **WSL:** Windows の PowerShell で `wsl --shutdown` を実行してから、Ubuntu のターミナルを開き直します。

開き直したら、sudo なしで動くことを確かめます。

```bash
groups                       # 一覧に docker があれば OK
docker run --rm hello-world  # 「Hello from Docker!」と出れば OK
```

うまくいかないとき:

- **`~/.docker/config.json: permission denied` と出る:** 以前に `sudo docker ...` を実行したため、設定フォルダーの持ち主が root になっています。`sudo chown -R "$USER":"$USER" ~/.docker` で直します。
- **WSL で `docker` が見つからない、またはつながらない:** Docker Desktop が起動しているか、WSL 統合がオンになっているかを確かめてください（上の「Docker」の項目を参照）。WSL の中に `docker.io` などで別に Docker をインストールしていると Docker Desktop とぶつかるので、その場合は `sudo apt remove docker.io` などで削除してください。
- **WSL で `error getting credentials ... docker-credential-desktop.exe: exec format error` と出る:** Docker が、ログイン情報を取り出すために Windows 側のプログラムを呼ぼうとして失敗しています。`~/.docker/config.json` を開き、次の行を削除して保存してください（`python` などの公開されているイメージを取ってくるだけなら、ログイン情報はいりません）。
  ```json
  "credsStore": "desktop.exe"
  ```
  削除したあとに `,` が余って `{ , }` のような形になったら、その `,` も消してください。中身が空になったら `{}` だけを残します。Docker Desktop が更新されたときなどに、この行が戻ってくることがあります。同じエラーが出たら、もう一度削除してください。
- **それでも Docker のエラーで止まるとき:** 上の手順で直らない場合（例: `permission denied`）は、とりあえず `sudo` を付けて実行してください。
  ```bash
  sudo make up    # make down、make test、make reset も同じ
  ```
  `sudo` を付けてよいのは、Docker を使うこの 4 つだけです。`make setup`、`make chrome`、`make e2e` には付けないでください。プロジェクトのフォルダーに root のファイルができて、あとで sudo なしでは消せなくなります。

`docker` グループに入ると、そのユーザーは Docker を通じてパソコンの管理者（root）と同じことができるようになります。自分専用の開発用パソコンや WSL では問題ありませんが、共用のサーバーでは管理者に相談してください。

### WSL での注意点

- リポジトリは `~/projects/duty-allocation` のように Linux 側にクローンし、VS Code の **WSL 拡張機能**で開いてください。
  1. Windows の VS Code で、拡張機能（`Ctrl+Shift+X`）から **WSL**（`ms-vscode-remote.remote-wsl`、Microsoft 製）をインストールします。
  2. `F1` を押して **WSL: Open Folder in WSL...** を選び、`/home/<ユーザー名>/projects/duty-allocation` を開きます。WSL のターミナルで、リポジトリのフォルダーに移動して `code .` を実行しても開けます。
  3. 左下に **WSL: Ubuntu** と表示されていれば、WSL につながっています。VS Code の中のターミナルも、そのまま WSL のターミナルとして使えます。
- WSL 拡張機能を使わずに、`\\wsl.localhost\...` のフォルダーを Windows の VS Code でそのまま開かないでください。Git for Windows がファイルの実行権限を読み取れず、変えていないファイル（`.githooks/` や `scripts/` など）が「変更あり」と表示されます。これをコミットすると、ほかのメンバーの環境で Git のフック（`main` への直接コミットを止める仕組みなど）が動かなくなります。
- `code .` で `Exec format error` と出るときは、上の **WSL: Open Folder in WSL...** の方法で開いてください。
- Windows 側（例: `C:\projects\duty-allocation`）にクローンして Git for Windows で作業することもできますが、WSL から読み書きするのが遅いため、`make setup` や `make up` に時間がかかります。その場合も、`make` などのコマンドは WSL のターミナルで `/mnt/c/projects/duty-allocation` に移動して実行します。

## はじめかた

```bash
make setup
make up DEMO=1
```

`DEMO=1` はデモモードです。サンプルのユーザーと任務の種類が作られ、デモ用の時計が使えます（下記）。開発中や発表のときは、いつも `make up DEMO=1` で起動してください。

起動が終わると、ターミナルに「ブラウザーで http://127.0.0.1:8000 を開いてください」と表示されます。そのページを開き、下のサンプルユーザーでログインして、管理者は管理者ページ、一般ユーザーはマイページが表示されれば成功です。ログはこのターミナルに流れ続け、Ctrl+C でアプリが停止します。

Uvicorn が表示する `http://0.0.0.0:8000` は、コンテナの中で待ち受けているアドレスです。ブラウザーではこのアドレスではなく、`http://127.0.0.1:8000` を開いてください。

### サンプルユーザー

アプリの起動時に `backend/app/seed.py` が作成します。同じユーザーIDがすでにあれば何もしません（変更した内容は、再起動しても元に戻りません）。

- **いつも作る:** マスター管理者（`master`）。最初にログインして、管理者を追加するためのアカウントです。本番で使うときは、ログインしてすぐに「アカウント設定」でパスワードを変えてください。
- **デモモード（`make up DEMO=1`）のときだけ作る:** 管理者（`admin`）と一般ユーザー（`alice`、`bob`、`carol`）。サンプルの任務の種類（トイレ掃除、ゴミ出し、共用スペースの掃除、受付当番、備品の補充、夜間の見回り）も作ります（同じ名前の任務の種類がすでにあれば、無効のものでも作りません）。

| ユーザーID | パスワード | 作るとき |
|---|---|---|
| `master`（マスター管理者） | `master-password` | いつも |
| `admin`（管理者） | `admin-password` | デモモード |
| `alice` | `alice-password` | デモモード |
| `bob` | `bob-password` | デモモード |
| `carol` | `carol-password` | デモモード |

管理者でログインすると管理コンソールが開きます。

- **ダッシュボード:** 有効な一般ユーザー数・管理者数・任務数と、前回のログイン日時を表示します。
- **ユーザー管理:** ユーザー（名前・ID・初期パスワード）を追加し、有効・無効を切り替えます。「ポイント調整」から、有効な一般ユーザーのポイントを加算・減算できます（0 未満にはできません）。理由の入力欄は今後の記録機能のためのもので、現在は保存されません。管理者は「管理者も表示」をオンにしたときだけ一覧に表示されます。一般ユーザーの「非番日程」から、そのユーザーの非番日時を過去のものも含めて確認し、削除できます（下記のルールに関係なく、いつでも削除できます）。
- **任務種類の管理:** 任務種類（名前・ポイント）を追加し、有効・無効を切り替えます。
- **非番タイムライン:** 有効な一般ユーザー全員の非番の日時を、1 週間ずつ横棒で表示します（マイページと同じ内容）。
- **詳細設定:** 非番日時登録のルールを切り替えます（下記）。
- **アカウント設定:** ログイン中の管理者のパスワードを変更します。

履歴の ID を残すため、データは削除せずに無効にします。無効のユーザーはログインできません。無効のデータは「無効も表示」をオンにすると一覧に表示されます。

マスター管理者も、同じログイン画面からログインします。ログイン後の画面は管理者と同じで、管理者のすべての機能に加えて、「管理者の管理」で管理者の追加、パスワードの再設定、有効・無効の切り替えができます。管理者も削除せずに無効にします。管理者の有効・無効を切り替えられるのはマスター管理者だけです。マスター管理者は、ユーザー一覧や管理者一覧には表示されません。

一般ユーザーはマイページで、自分のポイント、メンバー、前回のログイン日時を確認できます。「非番日時登録」で非番の日時を登録し、「任務の応募」で受付中の抽選の任務に応募・取り消しができ（自分の応募の状態や抽選の結果、これから受付が始まる抽選や、抽選のない期間も見られる）、「非番タイムライン」でメンバー全員の非番の日時（公開メモも含む）を 1 週間ずつ確認でき、「アカウント設定」で自分のパスワードを変更できます。どの役割でも、パスワードを変更すると、ほかの端末やブラウザーからはログアウトします。

非番日時登録のルールは、管理者画面の「詳細設定」でそれぞれオン・オフを切り替えられます（初期値はどちらもオフ。設定は `app_settings` テーブルに保存します）。

- **過去にかかる非番日時の登録・変更・削除を拒否する:** 一部でも過去にかかる非番日時は登録できません。すでに始まっている非番日時（終わったものも含む）は、変更も削除もできません。
- **期間が重なる非番日時の登録・変更を拒否する:** 同じユーザーの登録済みの非番日時と期間が重なるものは、登録・変更できません（端が接するだけなら登録できます）。

応募中・担当の任務と時間が重なる非番日時は、設定にかかわらず登録・変更できません（先に応募を取り消します）。

任務の応募のルールも「詳細設定」で切り替えられます。

- **時間が重なる任務への応募を拒否する（初期値はオン）:** 応募中の任務と時間が重なるほかの任務には応募できません。オフにしても、担当が決まっている任務や、自分の非番の日時と重なる任務には応募できません。

ユーザーが自分では変更・削除できなくなった非番日時は、管理者がユーザー管理の「非番日程」から削除できます。管理者による削除は、これらのルールに関係なく、いつでもできます。

以前のスキーマのデータベースが残っていると、起動時に「データベースのスキーマが古いです」というエラーになります。`make reset` で作り直してから、もう一度 `make up` を実行してください。

### デモ用の時計

`make up DEMO=1` で起動すると、発表やテストのために、アプリの時刻を進めたり戻したりできます。

- ログイン画面の「デモ用の時計」ボタンか、http://127.0.0.1:8000/time.html から開きます。ログインしていなくても使えます。
- 1 日・1 時間・10 分ずつ進める・戻すボタンと、日時を指定する欄があります。
- 有効なあいだは、すべてのページの一番上に、アプリの時刻が黄色い帯で表示されます。
- 抽選の受付、期間が始まったか、非番の日程が過去か、ログイン日時の表示 などは、すべてこの時刻で動きます。時刻は全員で共通です。
- ログインの有効期限だけは実際の時刻で決まるので、時間を進めてもログアウトはされません。
- ずらした時間はデータベース（`demo_clock` テーブル）に保存するので、サーバーを再起動しても残ります。

### データベースを見る（デモモード）

`make up DEMO=1` で起動すると、データベースの中身をブラウザーで見られるツール（[pgweb](https://github.com/sosedoff/pgweb)）も起動します。http://127.0.0.1:8081 を開くか、ログイン画面の「データベースを見る」ボタンか、ページの上の帯のリンクから開きます。

- テーブルの一覧から中身を見たり、SQL の SELECT を実行したりできます。応募したら `assignment` に行ができたか、などを確かめるのに使います。
- 読み取り専用なので、ここからはデータを変えられません（変えるときは、アプリの画面か `make psql` を使います）。
- このパソコンからだけ開けます。`make up`（`DEMO=1` なし）では起動しません。

`make up`（`DEMO=1` なし）で起動すると、ずらした時間は 0（実際の時刻）に戻り、時計の API はなくなり、ボタンも帯も表示されません。サンプルのユーザーと任務の種類も作りません（前にデモモードで作ったものは残ります）。`make e2e` は、始める前に時計を実際の時刻に戻します。

### E2E テスト用のシステムライブラリ

`make setup`（`make chrome`）は Chrome と ChromeDriver を `downloads/` にダウンロードしますが、それらが使う共有ライブラリ（`libnss3`、`libnspr4`、`libasound2`、GTK など）は OS 側に必要です。WSL や最小構成の Ubuntu には入っていないことが多いので、`make setup` のあとに一度だけ、Chrome が同梱しているパッケージ一覧から apt でインストールしてください。

```bash
sudo apt-get satisfy -y --no-install-recommends "$(paste -sd, downloads/chrome-linux64/deb.deps)"
```

Chrome のバージョンを上げて必要なライブラリが増えた場合も、同じコマンドを実行してください。

ライブラリが足りないと、`make e2e` が次のエラーで失敗します。

```
WebDriverException: Message: Service .../chromedriver unexpectedly exited. Status code was: 127
```

足りないライブラリは次のコマンドで確認できます。

```bash
ldd downloads/chromedriver-linux64/chromedriver downloads/chrome-linux64/chrome | grep "not found"
```

## コマンド

| コマンド | 内容 |
|---|---|
| `make setup` | ローカルの Python 環境を準備し、Chrome をダウンロードします。Git のフック（`main` への直接のコミットを止める、ブランチが古いと知らせる）も有効にします |
| `make branch NAME=feat/xxx` | 最新の `origin/main` から作業用のブランチを作ります。新しい作業は、必ずこれで始めてください |
| `make chrome` | Chrome と ChromeDriver の最新版を `downloads/` にダウンロードします（バージョン指定: `make chrome VERSION=142.0.7444.59`） |
| `make up` | アプリをビルドして起動し、ログを表示します。`make up DEMO=1` でデモモード（サンプルのユーザーと任務の種類、デモ用の時計、データベースを見るツール）にします。開発中は、いつもデモモードで起動します |
| `make down` | コンテナ（デモモードのツールも含む）を停止して削除します（データベースのデータは残ります） |
| `make test` | Docker 内でユニットテストを実行します |
| `make e2e` | ローカルで Selenium テストを実行します（別のターミナルで `make up DEMO=1` が必要です。サンプルユーザーがいないと、理由を出して止まります）。画面の操作の結果は `127.0.0.1:5432` のデータベースを直接読んで確かめます。`make e2e V=1` で Chrome のウィンドウを表示し、テスト名を一覧表示します |
| `make reset` | **データベースのデータをすべて削除します**。次の `make up` で `db/init.sql` から作り直されます（アプリは起動しません） |
| `make psql` | データベースに psql で接続します（別のターミナルで `make up` が必要です）。`\q` で終了します。ここでの変更はそのままアプリに反映されます |

`make test` は、データベースが起動していなければ起動します。アプリを起動していない場合は、終わったあとに `make down` で停止してください。

## 変更するとき

- **ブランチ:** 新しい作業は `make branch NAME=feat/xxx` で、最新の `origin/main` から始めます。ブランチを切り替えたときや Claude Code を起動したときに、`origin/main` の新しいコミットが入っていなければ「注意:」と表示されます。そのブランチで作業を続けるなら、先に `git merge origin/main` で取り込んでください。
- **スキーマ:** テーブルの関係と、割り当て・抽選の流れは `docs/database.md` にまとめています。`db/init.sql` を編集して `make reset` を実行し、`make up` で起動します。このスクリプトはデータベースが空のときだけ実行されます。これは一時的な方法で、チームでスキーマ変更を共有し始める前に Alembic のマイグレーションへ移行します。
- **日時:** 日時はすべてタイムゾーンなしの日本時間で扱います（データベースは `TIMESTAMP`、API は `2026-12-01T09:00:00` の形）。新しい日時の列も `TIMESTAMPTZ` ではなく `TIMESTAMP` にし、SQL の現在時刻には `now()` や `LOCALTIMESTAMP` ではなく `app_now()` を使ってください（デモ用の時計に合わせるため。ログインのセッションの期限だけは `LOCALTIMESTAMP`）。フロントエンドで今の日時が必要なときは、`dates.js` の `nowInJapan()` を使います。フロントエンドでは `dates.js` の `parseDateTime` などを使い、`new Date("2026-12-01T09:00")` のようにブラウザーのタイムゾーンで読まないでください。
- **依存パッケージ:** `uv add <パッケージ名>` を実行し、`pyproject.toml` と `uv.lock` をコミットしてから、`make up` で再ビルドします。
- **パスワード:** `docker-compose.yml` にあるデータベースのパスワードは開発用です。LINE のトークンなどの本物の秘密情報は絶対にコミットしないでください。

## ディレクトリ構成

| パス | 内容 |
|---|---|
| `backend/app/` | FastAPI アプリ。`main.py` は起動時の確認と API の登録だけ |
| `backend/app/routers/` | API。機能ごとに 1 ファイル（`users.py`、`unavailable.py` など）。新しい API はここに追加して、`main.py` の `ROUTERS` に加える |
| `backend/tests/` | ユニットテスト（Docker 内で実行） |
| `frontend/` | FastAPI が配信する静的ページ |
| `db/init.sql` | スキーマの草案 |
| `docs/` | 設計の資料（データベースは `docs/database.md`） |
| `e2e/` | Selenium テスト（Docker の外で実行） |
