#!/usr/bin/env python3
"""Scenario 的 Uvicorn 入口；应用装配位于 application。"""

from application import create_app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
