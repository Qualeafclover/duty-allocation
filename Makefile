.PHONY: setup chrome up down test e2e reset psql branch

# Local Python environment, Chrome for e2e tests, and Git hooks
setup: chrome
	uv sync --group e2e
	git config core.hooksPath .githooks

# 最新の origin/main から作業用のブランチを作る: `make branch NAME=feat/xxx`
# 変更中のファイルは、新しいブランチにそのまま引き継がれる
branch:
	@test -n "$(NAME)" || { echo "ブランチ名を指定してください: make branch NAME=feat/xxx"; exit 1; }
	git fetch origin main
	git switch -c $(NAME) origin/main

# Download Chrome and ChromeDriver: latest, or `make chrome VERSION=142.0.7444.59`
chrome:
	bash scripts/download_chrome.sh $(VERSION)

# Start the app and stream logs: http://127.0.0.1:8000
# `make up DEMO=1` でデモモード: サンプルのユーザーと任務の種類を作り、
# デモ用の時計（http://127.0.0.1:8000/time.html）と、データベースを見るツール（http://127.0.0.1:8081）を使えるようにする。
# `make e2e` にはデモモードが必要
up:
	DEMO_MODE=$(if $(filter 1,$(DEMO)),true,false) docker compose $(if $(filter 1,$(DEMO)),--profile demo) up --build

# デモモードのツール（dbviewer）も止める
down:
	docker compose --profile demo down

# Unit tests, inside Docker
test:
	docker compose run --rm backend python -m pytest

# E2E tests, on your machine; run `make up DEMO=1` in another terminal first (they use the sample users)
# `make e2e V=1` shows the Chrome window and prints each test name
e2e:
	uv run --group e2e pytest e2e/ $(if $(V),-v --headed)

# データベースのデータをすべて削除する（アプリは起動しない）
# 次の `make up` で db/init.sql から作り直される
reset:
	docker compose --profile demo down -v

# データベースに psql で接続する（別のターミナルで `make up` しておく）。\q で終了
psql:
	docker compose exec db psql -U duty -d duty
