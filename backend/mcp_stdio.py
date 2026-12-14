"""Точка входа MCP-сервера для клиентов, которые не умеют задавать рабочую папку.

Python кладёт папку этого файла в sys.path, поэтому `app` импортируется из любого cwd:
    C:\\...\\Recova\\backend\\.venv\\Scripts\\python.exe C:\\...\\Recova\\backend\\mcp_stdio.py
"""

from app.mcp_server import main

if __name__ == "__main__":
    main()
