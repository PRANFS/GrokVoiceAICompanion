"""
Grok Voice AI Companion - Run Script

Simple script to start the FastAPI server.
"""

import os
import sys

# Add app directory to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'app'))

if __name__ == "__main__":
    import uvicorn
    from dotenv import load_dotenv
    
    # Load environment variables
    load_dotenv()
    
    port = int(os.getenv("PORT", "8080"))
    # 127.0.0.1 = this computer only. Set HOST=0.0.0.0 in .env to accept
    # connections from other devices on the network (an empty value counts as unset).
    host = os.getenv("HOST", "").strip() or "127.0.0.1"

    print("\n" + "=" * 50)
    print("🚀 Grok Voice AI Companion")
    print("=" * 50)
    print(f"📍 Open in browser: http://localhost:{port}")
    print(f"🔌 WebSocket: ws://localhost:{port}/ws")
    print("=" * 50)
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"⚠️  Listening on {host}: other devices on your network can use the app")
        print("   and spend your xAI credits. Their browsers allow the microphone and")
        print("   webcam only over HTTPS.")
    print("\nPress Ctrl+C to stop the server\n")

    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        reload=True,
        log_level="info"
    )
