from app import create_app
from app.extensions import socketio
app = create_app()

if __name__ == '__main__':
    socketio.run(
        app,
        host="0.0.0.0",
        port=5200,
        debug=False,                # 开发期打开
        allow_unsafe_werkzeug=True, # 避免 dev server 的安全限制提示
        )
