import os

import pytest
from sqlalchemy import create_engine, text

engine = create_engine(os.environ["DATABASE_URL"])


@pytest.fixture
def conn():
    """テストごとにトランザクションを開き、終わったらロールバックする。
    テストで追加・変更・削除したデータは残らず、開発用のデータベースはそのまま"""
    with engine.connect() as connection:
        transaction = connection.begin()
        # デモ用の時計で時間をずらしていても、テストの中では実際の時刻にする（ロールバックで元に戻る）
        connection.execute(text("UPDATE demo_clock SET offset_interval = '0'"))
        try:
            yield connection
        finally:
            transaction.rollback()
