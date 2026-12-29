import eventlet
eventlet.monkey_patch()  # 进行猴子补丁操作
from flask import Flask
from .views.routes import main_bp
from .views.file import file_bp
from .config import Config
from .extensions import init_extensions,register_namespaces

def create_app():
    app = Flask(__name__, template_folder="../templates", static_folder="../static",static_url_path="/vsc-like/static")
    app.config.from_object(Config)
    @app.route('/')
    def hello():
        return 'Hello, World!'

    # 注册蓝图
    app.register_blueprint(main_bp)
    app.register_blueprint(file_bp)
    # 初始化SocketIO
    init_extensions(app)

    register_namespaces(app)

    return app
