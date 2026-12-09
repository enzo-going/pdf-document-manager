"""
Rotas para gerenciamento de documentos com autenticação JWT
"""

import uuid
from app.services.batch_processor import batch_processor
from app.services.metadata_validator import MetadataValidator
from flask import Blueprint, request, jsonify, send_file, current_app
from werkzeug.exceptions import RequestEntityTooLarge
from flask_jwt_extended import current_user, jwt_required, get_jwt_identity
from werkzeug.utils import secure_filename
from werkzeug.datastructures import FileStorage
import os
from datetime import datetime
from app.extensions import db
from app.models import Document, AuditLog, User
from app.services.pdf_service import PDFService
from app.utils.helpers import allowed_file, erro_interno
from app.utils.decorators import user_required

documents_bp = Blueprint('documents', __name__)


@documents_bp.errorhandler(RequestEntityTooLarge)
def handle_file_too_large(e):
    max_size_mb = current_app.config.get('MAX_FILE_SIZE_MB', 50)
    return jsonify({
        'success': False,
        'message': f'Arquivo muito grande! Tamanho máximo permitido: {max_size_mb}MB'
    }), 413


def _remover_arquivo(caminho):
    """Apaga o PDF do disco depois que o banco já confirmou a exclusão.

    Na ordem inversa, uma falha no commit desfazia a exclusão no banco, mas o
    arquivo já tinha sumido: o documento voltava apontando para o nada. Falhar
    aqui (arquivo aberto por outro processo no Windows, por exemplo) só deixa um
    arquivo órfão na pasta, registrado no log.
    """
    if not caminho or not os.path.exists(caminho):
        return
    try:
        os.remove(caminho)
    except OSError:
        current_app.logger.exception('Documento excluído, mas o arquivo ficou no disco: %s', caminho)


def formatFileSize(bytes_size):
    """Formata bytes em formato legível"""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if bytes_size < 1024.0:
            return f"{bytes_size:.2f} {unit}"
        bytes_size /= 1024.0
    return f"{bytes_size:.2f} TB"


@documents_bp.route('/upload', methods=['POST'])
@jwt_required()
@user_required
def upload_documents():
    """Upload de múltiplos PDFs com autenticação"""
    current_user_id = get_jwt_identity()
    user_id_int = int(current_user_id)
    
    # Obter arquivos do request
    files = []
    if 'files[]' in request.files:
        files.extend(request.files.getlist('files[]'))
    if 'files' in request.files:
        files.extend(request.files.getlist('files'))
    if 'file' in request.files:
        files.append(request.files['file'])
    
    if not files or files[0].filename == '':
        return jsonify({'success': False, 'message': 'Nenhum arquivo enviado'}), 400
    
    results = []
    upload_folder = current_app.config['UPLOAD_FOLDER']
    max_file_size = current_app.config['MAX_FILE_SIZE']
    max_file_size_mb = current_app.config['MAX_FILE_SIZE_MB']
    
    pdf_service = PDFService()
    
    for file in files:
        if not isinstance(file, FileStorage) or not file or not file.filename:
            continue
        
        # Verificar tamanho
        file.seek(0, 2)
        file_size = file.tell()
        file.seek(0)
        
        if file_size > max_file_size:
            results.append({
                'filename': file.filename,
                'success': False,
                'error': f'Arquivo muito grande ({formatFileSize(file_size)}). Máximo permitido: {max_file_size_mb}MB'
            })
            continue
        
        if not allowed_file(file.filename):
            results.append({
                'filename': file.filename,
                'success': False,
                'error': 'Apenas arquivos PDF são permitidos'
            })
            continue
        
        try:
            filename = secure_filename(file.filename)
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            # Só o horário não bastava: dois PDFs com o mesmo nome no mesmo
            # segundo (o mesmo envio, por exemplo) caíam no mesmo arquivo e o
            # segundo sobrescrevia o primeiro.
            unique_filename = f"{timestamp}_{uuid.uuid4().hex[:8]}_{filename}"
            filepath = os.path.join(upload_folder, unique_filename)
            
            # Salvar arquivo
            file.save(filepath)
            
            # Validar PDF
            is_valid, message = pdf_service.validate_pdf(filepath)
            if not is_valid:
                os.remove(filepath)
                results.append({
                    'filename': filename,
                    'success': False,
                    'error': message
                })
                continue
            
            # Calcular hash
            file_hash = pdf_service.calculate_hash(filepath)
            
            # Verificar duplicata
            existing = Document.query.filter_by(file_hash=file_hash).first()
            if existing:
                os.remove(filepath)
                results.append({
                    'filename': filename,
                    'success': False,
                    'error': 'Arquivo duplicado já existe no sistema'
                })
                continue
            
            # Informações do arquivo
            page_count = pdf_service.get_page_count(filepath)
            
            # ✅ CORREÇÃO 1: Title automático com "Prontuário de"
            clean_filename = filename.replace('.pdf', '').replace('.PDF', '')
            auto_title = f"Prontuário de {clean_filename}"
            
            # Criar documento
            document = Document(
                filename=unique_filename,
                original_filename=filename,
                file_path=filepath,
                file_size=file_size,
                file_hash=file_hash,
                title=auto_title,  # ✅ TITLE AUTOMÁTICO
                uploaded_by=user_id_int
            )
            
            db.session.add(document)
            db.session.flush()
            
            # Log de auditoria
            audit = AuditLog(
                document_id=document.id,
                user_id=user_id_int,
                action='upload',
                description=f'Documento "{auto_title}" enviado ({page_count} páginas)',
                ip_address=request.remote_addr,
                user_agent=request.headers.get('User-Agent', '')[:500] if request.headers.get('User-Agent') else None
            )
            
            db.session.add(audit)
            db.session.commit()
            
            results.append({
                'filename': filename,
                'success': True,
                'document_id': document.id,
                'title': auto_title,  # ✅ Retornar o título gerado
                'hash': file_hash,
                'size': file_size,
                'pages': page_count
            })
            
        except Exception:
            db.session.rollback()
            if os.path.exists(filepath):
                os.remove(filepath)
            current_app.logger.exception('Falha ao processar upload')
            results.append({
                'filename': getattr(file, 'filename', 'unknown'),
                'success': False,
                'error': 'Não foi possível processar este arquivo'
            })
    
    success_count = len([r for r in results if r.get('success')])
    
    return jsonify({
        'success': success_count > 0,
        'message': f'{success_count} de {len(results)} arquivos processados',
        'data': results
    }), 200


@documents_bp.route('/', methods=['GET'])
@jwt_required()
def list_documents():
    """Lista documentos com filtros e paginação"""
    query = Document.accessible_to(current_user)
    
    # Filtros
    search = request.args.get('search')
    if search:
        query = query.filter(
            db.or_(
                Document.title.ilike(f'%{search}%'),
                Document.author.ilike(f'%{search}%'),
                Document.original_filename.ilike(f'%{search}%')
            )
        )
    
    doc_type = request.args.get('doc_type')
    if doc_type:
        # ✅ CORREÇÃO 2: Normalizar doc_type na busca também
        query = query.filter(Document.doc_type == doc_type.lower())
    
    # Paginação
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 20, type=int), 100)
    
    pagination = query.order_by(Document.uploaded_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    
    return jsonify({
        'success': True,
        'data': {
            'documents': [doc.to_dict() for doc in pagination.items],
            'pagination': {
                'total': pagination.total,
                'pages': pagination.pages,
                'current_page': page,
                'per_page': per_page
            }
        }
    }), 200


@documents_bp.route('/<int:doc_id>', methods=['GET'])
@jwt_required()
def get_document(doc_id):
    """Retorna detalhes de um documento"""
    document = Document.accessible_to(current_user).filter_by(id=doc_id).first_or_404()
    doc_dict = document.to_dict()
    
    if current_user.has_permission('manage_users') or document.uploaded_by == current_user.id:
        recent_logs = document.audit_logs.order_by(AuditLog.timestamp.desc()).limit(10).all()
        doc_dict['audit_logs'] = [log.to_dict() for log in recent_logs]
    
    return jsonify({
        'success': True,
        'data': doc_dict
    }), 200


@documents_bp.route('/<int:doc_id>/shares', methods=['GET', 'PUT'])
@jwt_required()
@user_required
def manage_document_shares(doc_id):
    """Dono ou administrador pode definir explicitamente os leitores."""
    document = Document.accessible_to(current_user, write=True).filter_by(id=doc_id).first_or_404()
    if request.method == 'PUT':
        data = request.get_json(silent=True)
        ids = data.get('user_ids') if isinstance(data, dict) else None
        if not isinstance(ids, list) or len(ids) > 100 or any(type(value) is not int or value < 1 for value in ids):
            return jsonify({'error': 'Informe até 100 IDs numéricos de usuários em user_ids.'}), 400
        reader_ids = set(ids) - {document.uploaded_by}
        readers = User.query.filter(User.id.in_(reader_ids), User.is_active.is_(True)).all()
        if len(readers) != len(reader_ids):
            return jsonify({'error': 'Um ou mais usuários não existem ou estão inativos.'}), 400
        document.readers = readers
        db.session.add(AuditLog(document_id=document.id, user_id=current_user.id, action='shares_updated'))
        db.session.commit()
    return jsonify({'user_ids': sorted(reader.id for reader in document.readers)})


@documents_bp.route('/<int:doc_id>/metadata', methods=['POST'])
@jwt_required()
@user_required
def add_metadata(doc_id):
    """Adiciona metadados a um documento"""
    current_user_id = get_jwt_identity()
    user_id_int = int(current_user_id)
    
    document = Document.accessible_to(current_user, write=True).filter_by(id=doc_id).first_or_404()
    data = request.get_json() or {}
    
    try:
        # Atualizar metadados
        if 'title' in data:
            document.title = data['title']
        if 'subject' in data:
            document.subject = data['subject']
        if 'author' in data:
            document.author = data['author']
        if 'doc_type' in data:
            # ✅ CORREÇÃO 2: Normalizar para minúsculo
            document.doc_type = data['doc_type'].lower() if data['doc_type'] else None
        if 'keywords' in data:
            document.keywords = data['keywords']
        
        db.session.commit()
        
        # Log de auditoria
        audit = AuditLog(
            document_id=document.id,
            user_id=user_id_int,
            action='metadata_added',
            description=f'Metadados adicionados: {document.title}',
            ip_address=request.remote_addr,
            user_agent=request.headers.get('User-Agent', '')[:500] if request.headers.get('User-Agent') else None
        )
        db.session.add(audit)
        db.session.commit()
        
        return jsonify({
            'success': True,
            'message': 'Metadados adicionados com sucesso',
            'data': document.to_dict()
        }), 200
        
    except Exception:
        db.session.rollback()
        return erro_interno('Erro ao salvar os metadados')


@documents_bp.route('/<int:doc_id>/download', methods=['GET'])
@jwt_required()
def download_document(doc_id):
    """Download do PDF"""
    current_user_id = get_jwt_identity()
    user_id_int = int(current_user_id)
    
    document = Document.accessible_to(current_user).filter_by(id=doc_id).first_or_404()
    
    # Verificar se arquivo existe
    if not document.file_path or not os.path.exists(document.file_path):
        return jsonify({
            'success': False,
            'message': 'Arquivo não encontrado'
        }), 404
    
    # Log de auditoria
    audit = AuditLog(
        document_id=document.id,
        user_id=user_id_int,
        action='download',
        description='Download do arquivo',
        ip_address=request.remote_addr,
        user_agent=request.headers.get('User-Agent', '')[:500] if request.headers.get('User-Agent') else None
    )
    db.session.add(audit)
    db.session.commit()
    
    return send_file(
        document.file_path,
        as_attachment=True,
        download_name=document.original_filename
    )


@documents_bp.route('/<int:doc_id>', methods=['DELETE'])
@jwt_required()
@user_required
def delete_document(doc_id):
    """Deleta um documento"""
    current_user_id = get_jwt_identity()
    user_id_int = int(current_user_id)
    
    document = Document.accessible_to(current_user, write=True).filter_by(id=doc_id).first_or_404()
    
    try:
        # Log ANTES de deletar
        audit = AuditLog(
            document_id=document.id,
            user_id=user_id_int,
            action='document_deleted',
            description=f'Documento "{document.title or document.original_filename}" deletado',
            ip_address=request.remote_addr,
            user_agent=request.headers.get('User-Agent', '')[:500] if request.headers.get('User-Agent') else None
        )
        db.session.add(audit)
        db.session.flush()

        # Deletar do banco; o arquivo físico só sai depois do commit
        caminho = document.file_path
        db.session.delete(document)
        db.session.commit()
        _remover_arquivo(caminho)

        return jsonify({
            'success': True,
            'message': 'Documento deletado com sucesso'
        }), 200
        
    except Exception:
        db.session.rollback()
        return erro_interno('Erro ao deletar o documento')


@documents_bp.route('/delete_many', methods=['POST'])
@jwt_required()
@user_required
def delete_many_documents():
    """Deleta múltiplos documentos"""
    current_user_id = get_jwt_identity()
    user_id_int = int(current_user_id)
    
    data = request.get_json() or {}
    document_ids = data.get('document_ids', [])
    
    if not document_ids or not isinstance(document_ids, list):
        return jsonify({
            'success': False,
            'message': 'Nenhum documento selecionado'
        }), 400
    
    if len(document_ids) > 100:
        return jsonify({
            'success': False,
            'message': 'Máximo de 100 documentos por vez'
        }), 400
    
    deleted_count = 0
    errors = []
    caminhos = []

    try:
        for doc_id in document_ids:
            try:
                document = Document.accessible_to(current_user, write=True).filter_by(id=doc_id).first()
                if not document:
                    errors.append({'id': doc_id, 'error': 'Documento não encontrado'})
                    continue
                
                # Log antes de deletar
                audit = AuditLog(
                    document_id=document.id,
                    user_id=user_id_int,
                    action='document_deleted',
                    description=f'Documento "{document.title or document.original_filename}" deletado (lote)',
                    ip_address=request.remote_addr,
                    user_agent=request.headers.get('User-Agent', '')[:500] if request.headers.get('User-Agent') else None
                )
                db.session.add(audit)
                db.session.flush()

                # Arquivo é removido depois do commit, junto com os outros
                caminhos.append(document.file_path)
                db.session.delete(document)
                deleted_count += 1
                
            except Exception:
                current_app.logger.exception('Falha ao deletar o documento %s', doc_id)
                errors.append({'id': doc_id, 'error': 'Não foi possível deletar este documento'})
                continue

        db.session.commit()
        for caminho in caminhos:
            _remover_arquivo(caminho)

        return jsonify({
            'success': True,
            'message': f'{deleted_count} de {len(document_ids)} documentos deletados',
            'deleted': deleted_count,
            'errors': errors
        }), 200
        
    except Exception:
        db.session.rollback()
        return erro_interno('Erro ao deletar os documentos')


@documents_bp.route('/batch/metadata', methods=['POST'])
@jwt_required()
@user_required
def batch_add_metadata():
    """Adiciona metadados em lote"""
    current_user_id = get_jwt_identity()
    user_id_int = int(current_user_id)
    
    data = request.get_json() or {}
    document_ids = data.get('document_ids', [])
    metadata = data.get('metadata', {})
    
    # Validações
    if not document_ids or not isinstance(document_ids, list):
        return jsonify({
            'success': False,
            'message': 'Lista de IDs de documentos é obrigatória'
        }), 400
    
    if len(document_ids) > 50:
        return jsonify({
            'success': False,
            'message': 'Máximo de 50 documentos por lote'
        }), 400
    
    if not metadata or not isinstance(metadata, dict):
        return jsonify({
            'success': False,
            'message': 'Metadados são obrigatórios'
        }), 400
    
    # ✅ CORREÇÃO 2: Normalizar doc_type ANTES de validar
    if 'doc_type' in metadata and metadata['doc_type']:
        metadata['doc_type'] = metadata['doc_type'].lower()
    
    # Validar metadados
    validator = MetadataValidator()
    validation = validator.validate_metadata(metadata)
    
    if not validation['valid']:
        return jsonify({
            'success': False,
            'message': 'Metadados inválidos',
            'errors': validation['errors']
        }), 400
    
    # Verificar se documentos existem
    documents = Document.accessible_to(current_user, write=True).filter(Document.id.in_(document_ids)).all()
    if len(documents) != len(document_ids):
        return jsonify({
            'success': False,
            'message': 'Um ou mais documentos não foram encontrados'
        }), 404
    
    # Gerar ID da tarefa
    task_id = str(uuid.uuid4())
    
    # Submeter para processamento
    batch_processor.submit_task(
        task_id=task_id,
        document_ids=document_ids,
        metadata=metadata,
        user_id=user_id_int,
        ip_address=request.remote_addr
    )
    
    return jsonify({
        'success': True,
        'message': f'Processamento iniciado para {len(document_ids)} documentos',
        'task_id': task_id,
        'total_documents': len(document_ids)
    }), 202


@documents_bp.route('/batch/status/<task_id>', methods=['GET'])
@jwt_required()
def get_batch_status(task_id):
    """Retorna status de processamento em lote"""
    task_status = batch_processor.get_task_status(task_id, current_user.id)
    
    if not task_status:
        return jsonify({
            'success': False,
            'message': 'Tarefa não encontrada'
        }), 404
    
    return jsonify({
        'success': True,
        'task_id': task_id,
        'status': task_status['status'],
        'submitted_at': task_status['submitted_at'].isoformat(),
        'updated_at': task_status.get('updated_at').isoformat() if task_status.get('updated_at') else None,
        'result': task_status.get('result')
    }), 200


@documents_bp.route('/stats', methods=['GET'])
@jwt_required()
def document_stats():
    """Estatísticas rápidas de documentos"""
    documents = Document.accessible_to(current_user)
    total = documents.count()
    signed = documents.filter_by(is_signed=True).count()
    today = documents.filter(
        db.func.date(Document.uploaded_at) == datetime.utcnow().date()
    ).count()
    
    return jsonify({
        'success': True,
        'data': {
            'total_documents': total,
            'signed_documents': signed,
            'documents_today': today,
            'signing_rate': f"{(signed/total*100) if total > 0 else 0:.1f}%"
        }
    }), 200
