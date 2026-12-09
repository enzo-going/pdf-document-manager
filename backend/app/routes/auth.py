"""
Rotas de autenticação e gestão de usuários
"""

from flask import Blueprint, request, jsonify
from flask_jwt_extended import (
    current_user as authenticated_user,
    decode_token,
    get_jwt,
    jwt_required,
    get_jwt_identity,
    set_refresh_cookies,
    unset_refresh_cookies,
)
from datetime import datetime, timedelta, timezone
from app.extensions import db
from app.models import User, UserRole, AuditLog, UserSession
from app.utils.helpers import erro_interno

auth_bp = Blueprint('auth', __name__)


@auth_bp.after_request
def prevent_auth_caching(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


def token_response(body, tokens, *, use_cookie):
    if use_cookie:
        response = jsonify({**body, 'access_token': tokens['access_token']})
        set_refresh_cookies(response, tokens['refresh_token'])
        return response
    return jsonify({**body, **tokens})


# ==================== AUTENTICAÇÃO ====================

@auth_bp.route('/login', methods=['POST'])
def login():
    """
    Login de usuário
    ---
    POST /api/auth/login
    Body: { "email": "admin@example.com", "password": "your-password" }
    """
    data = request.get_json()
    
    # Validação básica
    if not data or not data.get('email') or not data.get('password'):
        return jsonify({'error': 'Email e senha são obrigatórios'}), 400
    
    # Buscar usuário
    user = User.query.filter_by(email=data['email']).first()
    
    if not user:
        return jsonify({'error': 'Credenciais inválidas'}), 401
    
    # Verificar senha
    if not user.check_password(data['password']):
        return jsonify({'error': 'Credenciais inválidas'}), 401
    
    # Verificar se usuário está ativo
    if not user.is_active:
        return jsonify({'error': 'Usuário desativado'}), 403
    
    # Atualizar último login
    user.last_login = datetime.utcnow()
    tokens = user.generate_tokens()
    db.session.commit()
    
    return token_response({
        'message': 'Login realizado com sucesso',
        'user': user.to_dict(),
    }, tokens, use_cookie=request.headers.get('X-Use-Session-Cookie') == '1'), 200


@auth_bp.route('/refresh', methods=['POST'])
@jwt_required(refresh=True, locations=['headers', 'cookies'])
def refresh():
    """Renova ambos os tokens sem estender a validade original da sessão."""
    claims = get_jwt()
    remaining = claims['exp'] - datetime.now(timezone.utc).timestamp()
    if remaining < 1:
        return jsonify({'error': 'Sessão expirada'}), 401
    session = db.session.get(UserSession, claims['sid'])
    if session is None:
        return jsonify({'error': 'Sessão revogada'}), 401
    tokens = session.tokens_for(authenticated_user, timedelta(seconds=remaining))
    refresh_jti = decode_token(tokens['refresh_token'])['jti']
    updated = UserSession.query.filter_by(id=session.id, refresh_jti=claims['jti']).update(
        {'refresh_jti': refresh_jti}, synchronize_session=False
    )
    if updated != 1:
        db.session.rollback()
        return jsonify({'error': 'Sessão revogada'}), 401
    db.session.commit()
    return token_response({'user': authenticated_user.to_dict()}, tokens,
                          use_cookie=not request.headers.get('Authorization')), 200


@auth_bp.route('/me', methods=['GET'])
@jwt_required()
def get_current_user():
    """Retorna dados do usuário autenticado"""
    try:
        user_id = get_jwt_identity()
        
        # ✅ CORREÇÃO 2: Converter string para int
        user = User.query.get(int(user_id))
        
        if not user:
            return jsonify({'error': 'Usuário não encontrado'}), 404
        
        return jsonify(user.to_dict()), 200
        
    except Exception:
        return erro_interno('Erro ao carregar o usuário', chave='error')


@auth_bp.route('/logout', methods=['POST'])
@jwt_required()
def logout():
    UserSession.query.filter_by(id=get_jwt()['sid']).delete()
    db.session.commit()
    response = jsonify({'message': 'Logout realizado com sucesso'})
    unset_refresh_cookies(response)
    return response, 200


# ==================== GESTÃO DE USUÁRIOS (ADMIN) ====================

@auth_bp.route('/users', methods=['GET'])
@jwt_required()
def list_users():
    """
    Lista todos os usuários (apenas admin)
    ---
    GET /api/auth/users
    Header: Authorization: Bearer {access_token}
    """
    user_id = get_jwt_identity()
    
    # ✅ CORREÇÃO 3: Converter string para int
    current_user = User.query.get(int(user_id))
    
    # Verificar se é admin
    if not current_user or not current_user.has_permission('manage_users'):
        return jsonify({'error': 'Acesso negado'}), 403
    
    # Listar todos os usuários
    users = User.query.all()
    
    return jsonify({
        'users': [user.to_dict() for user in users],
        'total': len(users)
    }), 200


@auth_bp.route('/users', methods=['POST'])
@jwt_required()
def create_user():
    """
    Cria novo usuário (apenas admin)
    ---
    POST /api/auth/users
    Header: Authorization: Bearer {access_token}
    Body: {
        "email": "user@example.com",
        "name": "Nome do Usuário",
        "password": "senha123",
        "role": "user"  # admin, user, viewer
    }
    """
    user_id = get_jwt_identity()
    
    # ✅ CORREÇÃO 4: Converter string para int
    current_user = User.query.get(int(user_id))
    
    # Verificar se é admin
    if not current_user or not current_user.has_permission('manage_users'):
        return jsonify({'error': 'Acesso negado'}), 403
    
    data = request.get_json()
    
    # Validações
    if not data or not all(k in data for k in ['email', 'name', 'password']):
        return jsonify({'error': 'Email, nome e senha são obrigatórios'}), 400
    
    # Verificar se email já existe
    if User.query.filter_by(email=data['email']).first():
        return jsonify({'error': 'Email já cadastrado'}), 409
    
    # Validar role
    role_str = data.get('role', 'user').upper()
    try:
        role = UserRole[role_str]
    except KeyError:
        return jsonify({'error': 'Role inválida. Use: admin, user ou viewer'}), 400
    
    # Criar usuário
    new_user = User(
        email=data['email'],
        name=data['name'],
        role=role,
        is_active=data.get('is_active', True)
    )
    new_user.set_password(data['password'])
    
    db.session.add(new_user)
    db.session.commit()
    
    # Log de auditoria
    log = AuditLog(
        action='create_user',
        description=f'Usuário {new_user.email} criado por {current_user.email}',
        user_id=current_user.id,
        document_id=None,
        ip_address=request.remote_addr,
        user_agent=request.headers.get('User-Agent')
    )
    db.session.add(log)
    db.session.commit()
    
    return jsonify({
        'message': 'Usuário criado com sucesso',
        'user': new_user.to_dict()
    }), 201


@auth_bp.route('/users/<int:user_id>', methods=['PUT'])
@jwt_required()
def update_user(user_id):
    """
    Atualiza dados de um usuário (apenas admin)
    ---
    PUT /api/auth/users/<user_id>
    Header: Authorization: Bearer {access_token}
    Body: { "name": "Novo Nome", "role": "admin", "is_active": true }
    """
    current_user_id = get_jwt_identity()
    
    # ✅ CORREÇÃO 5: Converter string para int
    current_user = User.query.get(int(current_user_id))
    
    # Verificar se é admin
    if not current_user or not current_user.has_permission('manage_users'):
        return jsonify({'error': 'Acesso negado'}), 403
    
    # Buscar usuário a ser atualizado
    user = User.query.get(user_id)
    if not user:
        return jsonify({'error': 'Usuário não encontrado'}), 404
    
    data = request.get_json()
    
    # Atualizar campos permitidos
    if 'name' in data:
        user.name = data['name']
    
    if 'email' in data and data['email'] != user.email:
        # Verificar se novo email já existe
        if User.query.filter_by(email=data['email']).first():
            return jsonify({'error': 'Email já cadastrado'}), 409
        user.email = data['email']
    
    if 'role' in data:
        try:
            user.role = UserRole[data['role'].upper()]
        except KeyError:
            return jsonify({'error': 'Role inválida'}), 400
    
    if 'is_active' in data:
        user.is_active = data['is_active']
    
    if 'password' in data:
        user.set_password(data['password'])

    if {'role', 'is_active', 'password'} & data.keys():
        UserSession.query.filter_by(user_id=user.id).delete()
    
    db.session.commit()
    
    return jsonify({
        'message': 'Usuário atualizado com sucesso',
        'user': user.to_dict()
    }), 200


@auth_bp.route('/users/<int:user_id>', methods=['DELETE'])
@jwt_required()
def delete_user(user_id):
    """
    Deleta um usuário (apenas admin)
    ---
    DELETE /api/auth/users/<user_id>
    Header: Authorization: Bearer {access_token}
    """
    current_user_id = get_jwt_identity()
    
    # ✅ CORREÇÃO 6: Converter string para int
    current_user = User.query.get(int(current_user_id))
    
    # Verificar se é admin
    if not current_user or not current_user.has_permission('manage_users'):
        return jsonify({'error': 'Acesso negado'}), 403
    
    # Não pode deletar a si mesmo
    if user_id == int(current_user_id):
        return jsonify({'error': 'Não é possível deletar seu próprio usuário'}), 400
    
    # Buscar usuário
    user = User.query.get(user_id)
    if not user:
        return jsonify({'error': 'Usuário não encontrado'}), 404
    
    # Deletar
    UserSession.query.filter_by(user_id=user.id).delete()
    db.session.delete(user)
    db.session.commit()
    
    return jsonify({'message': 'Usuário deletado com sucesso'}), 200


# ==================== TROCAR SENHA ====================

@auth_bp.route('/change-password', methods=['POST'])
@jwt_required()
def change_password():
    """
    Usuário troca sua própria senha
    ---
    POST /api/auth/change-password
    Header: Authorization: Bearer {access_token}
    Body: { "current_password": "antiga", "new_password": "nova" }
    """
    user_id = get_jwt_identity()
    
    # ✅ CORREÇÃO 7: Converter string para int
    user = User.query.get(int(user_id))
    
    if not user:
        return jsonify({'error': 'Usuário não encontrado'}), 404
    
    data = request.get_json()
    
    if not data or not all(k in data for k in ['current_password', 'new_password']):
        return jsonify({'error': 'Senha atual e nova senha são obrigatórias'}), 400
    
    # Verificar senha atual
    if not user.check_password(data['current_password']):
        return jsonify({'error': 'Senha atual incorreta'}), 401
    
    # Atualizar senha
    user.set_password(data['new_password'])
    UserSession.query.filter_by(user_id=user.id).delete()
    db.session.commit()
    
    return jsonify({'message': 'Senha alterada com sucesso'}), 200
