"""デモモード（`make up DEMO=1` で起動したとき）。

- サンプルのユーザー（管理者、alice、bob、carol）と、サンプルの任務の種類を作る（app/seed.py）
- デモ用の時計を使える（app/routers/demo_clock.py）

DEMO=1 なしで起動したときは、最初にログインするためのマスター管理者だけを作る"""
import os

ENABLED = os.environ.get("DEMO_MODE") == "true"
