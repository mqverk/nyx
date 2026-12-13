import asyncio
from nyx.web.app import create_default_app
app = create_default_app(announce=True)
import uvicorn
uvicorn.run(app, host="127.0.0.1", port=8765)
