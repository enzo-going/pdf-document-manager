"""
Factory da aplicação Flask
"""

import os
from datetime import datetime, timezone
from flask import Flask, jsonify, current_app
from app.extensions import db, bcrypt, jwt, cors
from app.config import config, PLACEHOLDER_SECRETS


@jwt.user_lookup_loader
def load_active_session(_jwt_header, claims):
    from app.models import User, UserSession

    session_id = claims.get('sid')
    if not isinstance(session_id, str):
        return None
    session = db.session.get(UserSession, session_id)
    if not session or str(session.user_id) != claims.get('sub'):
        return None
    if session.expires_at <= datetime.now(timezone.utc).timestamp():
        return None
    if claims.get('type') == 'refresh' and session.refresh_jti != claims['jti']:
        return None
    user = db.session.get(User, session.user_id)
    return user if user and user.is_active else None


def create_app(config_name=None):
    """Factory para criar a aplicação Flask

    Sem `config_name`, usa a variável FLASK_ENV (a mesma do .env) e cai em
    desenvolvimento quando ela não está definida.
    """
    if config_name is None:
        config_name = os.getenv('FLASK_ENV', 'development')
    if config_name not in config:
        raise ValueError(
            f"Ambiente '{config_name}' desconhecido. Use um destes: {', '.join(sorted(config))}"
        )

    app = Flask(__name__)

    # Carregar configuração
    app.config.from_object(config[config_name])
    _check_secrets(app, config_name)

    # Inicializar extensões
    db.init_app(app)
    bcrypt.init_app(app)
    jwt.init_app(app)
    allowed_origins = _cors_origins(app.config.get('CORS_ORIGINS', '*'))
    cors.init_app(app, resources={
        r"/api/*": {
            "origins": allowed_origins,
            "supports_credentials": allowed_origins != '*',
            "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            "allow_headers": ["Content-Type", "Authorization", "X-CSRF-TOKEN", "X-Use-Session-Cookie"]
        }
    })
    
    # ✅ CORREÇÃO CRÍTICA: Importar modelos ANTES de create_all()
    with app.app_context():
        # Importar todos os modelos para que SQLAlchemy os registre
        from app.models import User, Document, AuditLog  # noqa: F401 (registra as tabelas)
        
        try:
            # Agora o create_all() conhece os modelos
            db.create_all()
            app.logger.info("✅ Tabelas do banco de dados criadas com sucesso")
            
            # Verificar se as tabelas foram criadas
            inspector = db.inspect(db.engine)
            tables = inspector.get_table_names()
            app.logger.info(f"📋 Tabelas criadas: {', '.join(tables)}")
            
        except Exception as e:
            app.logger.error(f"❌ Erro ao criar tabelas: {e}")
    
    # Criar admin em contexto separado APÓS confirmar que tabelas existem.
    # Em testes (CREATE_ADMIN_ON_STARTUP=False) o admin não é criado: as
    # fixtures montam os usuários que cada teste precisa.
    if app.config.get('CREATE_ADMIN_ON_STARTUP', True):
        with app.app_context():
            try:
                create_default_admin()
            except Exception as e:
                app.logger.error(f"❌ Erro ao criar admin padrão: {e}")
    
    # Registrar blueprints
    try:
        from app.routes.documents import documents_bp
        app.register_blueprint(documents_bp, url_prefix='/api/documents')
        app.logger.info("✅ Rotas de documentos registradas")
    except ImportError as e:
        app.logger.warning(f"⚠️ Erro ao importar rotas de documentos: {e}")
    
    try:
        from app.routes.analytics import analytics_bp
        app.register_blueprint(analytics_bp, url_prefix='/api/analytics')
        app.logger.info("✅ Rotas de analytics registradas")
    except ImportError as e:
        app.logger.warning(f"⚠️ Erro ao importar rotas de analytics: {e}")

    try:
        from app.routes.auth import auth_bp
        app.register_blueprint(auth_bp, url_prefix='/api/auth')
        app.logger.info("✅ Rotas de autenticação registradas")
    except ImportError as e:
        app.logger.warning(f"⚠️ Erro ao importar rotas de autenticação: {e}")
    
    
    if app.debug:
        @app.route('/debug/routes')
        def list_routes():
            """Lista todas as rotas disponíveis (só existe em modo debug)"""
            routes = []
            for rule in app.url_map.iter_rules():
                methods = ', '.join(sorted(rule.methods - {'HEAD', 'OPTIONS'}))
                routes.append({
                    'endpoint': rule.endpoint,
                    'methods': methods,
                    'path': rule.rule
                })
            return jsonify(sorted(routes, key=lambda x: x['path'])), 200
    
    # Rota de teste
    @app.route('/')
    def index():
        return {
            'message': 'PDF Manager API v2.0',
            'status': 'online',
            'endpoints': {
                'documents': '/api/documents',
                'analytics': '/api/analytics'
            }
        }, 200
    
    @app.route('/health')
    def health():
        return {'status': 'healthy', 'database': 'connected'}, 200
    
    return app


def _check_secrets(app, config_name):
    """Em produção, recusa subir com segredo de exemplo; nos outros ambientes, só avisa."""
    keys = ['SECRET_KEY', 'JWT_SECRET_KEY']
    if app.config.get('CREATE_ADMIN_ON_STARTUP', True):
        keys.append('ADMIN_PASSWORD')
    weak = [key for key in keys if app.config.get(key, '') in PLACEHOLDER_SECRETS]
    if not weak:
        return
    if config_name == 'production':
        raise RuntimeError(
            f"Defina valores próprios para {', '.join(weak)} no .env antes de subir em produção: "
            "os valores de exemplo são públicos e permitem forjar tokens de qualquer usuário."
        )
    app.logger.warning(f"⚠️ Usando valor de exemplo em {', '.join(weak)} (aceito fora de produção)")


def _cors_origins(raw):
    """'*' libera todas as origens; senão, lista separada por vírgula."""
    origins = [origin.strip() for origin in raw.split(',') if origin.strip()]
    if not origins or '*' in origins:
        return '*'
    return origins


def create_default_admin():
    """Cria usuário admin padrão se não existir"""
    from app.models import User, UserRole
    
    try:
        admin_email = current_app.config.get('ADMIN_EMAIL', 'admin@example.com')
        admin_password = current_app.config.get('ADMIN_PASSWORD', 'change-me-in-production')

        # Verificar se admin já existe
        existing_admin = User.query.filter_by(email=admin_email).first()

        if not existing_admin:
            admin = User(
                email=admin_email,
                name='Administrador',
                role=UserRole.ADMIN,
                is_active=True
            )
            admin.set_password(admin_password)
            db.session.add(admin)
            db.session.commit()
            print(f"✅ Admin padrão criado: {admin_email}")
        else:
            print(f"ℹ️ Admin já existe: {admin_email}")
            
    except Exception as e:
        db.session.rollback()
        print(f"❌ Erro ao criar admin: {e}")
        raise
