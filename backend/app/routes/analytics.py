"""
Rotas para analytics e dashboard
"""

from flask import Blueprint, jsonify, request
from flask_jwt_extended import current_user, jwt_required
from datetime import datetime, timedelta
from sqlalchemy import func, desc
from app.extensions import db
from app.models import Document, AuditLog, User
from app.utils.helpers import erro_interno

analytics_bp = Blueprint('analytics', __name__)


@analytics_bp.route('/dashboard/summary', methods=['GET'])
@jwt_required()
def dashboard_summary():
    """Resumo geral do dashboard"""
    try:
        documents = Document.accessible_to(current_user)
        
        # Contadores básicos
        total_documents = documents.count()
        signed_documents = documents.filter_by(is_signed=True).count()
        
        # Documentos por período
        today = datetime.utcnow().date()
        documents_today = documents.filter(
            func.date(Document.uploaded_at) == today
        ).count()
        
        week_ago = datetime.utcnow() - timedelta(days=7)
        documents_week = documents.filter(
            Document.uploaded_at >= week_ago
        ).count()
        
        month_ago = datetime.utcnow() - timedelta(days=30)
        documents_month = documents.filter(
            Document.uploaded_at >= month_ago
        ).count()
        
        recent_query = documents.order_by(desc(Document.uploaded_at)).limit(5)

        recent_docs = [{
            'id': doc.id,
            'title': doc.title or doc.original_filename,
            'is_signed': doc.is_signed,
            'uploaded_at': doc.uploaded_at.isoformat()
        } for doc in recent_query.all()]
        
        # Usuários ativos (apenas admins)
        active_users = None
        total_users = None
        if current_user.has_permission('manage_users'):
            active_users = User.query.filter_by(is_active=True).count()
            total_users = User.query.count()
        
        return jsonify({
            'success': True,
            'data': {
                'totals': {
                    'documents': total_documents,
                    'signed_documents': signed_documents,
                    'documents_today': documents_today,
                    'documents_week': documents_week,
                    'documents_month': documents_month,
                    'active_users': active_users,
                    'total_users': total_users
                },
                'recent_documents': recent_docs,
                'signing_rate': round((signed_documents / total_documents * 100) if total_documents > 0 else 0, 1)
            }
        }), 200
        
    except Exception:
        return erro_interno('Erro ao montar o resumo do dashboard')


@analytics_bp.route('/charts/documents-timeline', methods=['GET'])
@jwt_required()
def documents_timeline():
    """Gráfico de documentos ao longo do tempo"""
    try:
        # Parâmetros de período
        days = request.args.get('days', 30, type=int)
        days = min(days, 365)  # Máximo 1 ano
        start_date = datetime.utcnow() - timedelta(days=days)
        
        query = db.session.query(
            func.date(Document.uploaded_at).label('date'),
            func.count(Document.id).label('count')
        )
        results = Document.accessible_to(current_user, query=query).filter(
            Document.uploaded_at >= start_date
        ).group_by(
            func.date(Document.uploaded_at)
        ).order_by('date').all()
        
        # ✅ CORREÇÃO: SQLite retorna string, não date object
        chart_data = []
        for date_str, count in results:
            try:
                # Converter string para date para poder formatar
                date_obj = datetime.fromisoformat(str(date_str)).date()
                chart_data.append({
                    'date': str(date_str),  # String ISO format: '2025-11-11'
                    'count': count,
                    'day_name': date_obj.strftime('%a')  # 'Seg', 'Ter', etc
                })
            except Exception:
                # Fallback: usar direto a string
                chart_data.append({
                    'date': str(date_str),
                    'count': count,
                    'day_name': ''
                })
        
        return jsonify({
            'success': True,
            'data': {
                'basic': chart_data,
                'period_days': days,
                'total_points': len(chart_data)
            }
        }), 200
        
    except Exception:
        return erro_interno('Erro ao montar a linha do tempo de documentos')


@analytics_bp.route('/charts/documents-by-type', methods=['GET'])
@jwt_required()
def documents_by_type():
    """Gráfico de documentos por tipo"""
    try:
        query = db.session.query(
            Document.doc_type,
            func.count(Document.id).label('count')
        )
        results = Document.accessible_to(current_user, query=query).filter(
            Document.doc_type.isnot(None)
        ).group_by(
            Document.doc_type
        ).order_by(desc('count')).all()
        
        chart_data = [{
            'type': doc_type or 'Sem tipo',
            'count': count
        } for doc_type, count in results]
        
        return jsonify({
            'success': True,
            'data': {
                'basic': chart_data
            }
        }), 200
        
    except Exception:
        return erro_interno('Erro ao montar o gráfico por tipo')


@analytics_bp.route('/charts/signature-status', methods=['GET'])
@jwt_required()
def signature_status():
    """Gráfico de status de assinaturas"""
    try:
        documents = Document.accessible_to(current_user)
        signed = documents.filter_by(is_signed=True).count()
        unsigned = documents.filter_by(is_signed=False).count()
        
        return jsonify({
            'success': True,
            'data': {
                'basic': [
                    {'status': 'Assinados', 'count': signed},
                    {'status': 'Não Assinados', 'count': unsigned}
                ]
            }
        }), 200
        
    except Exception:
        return erro_interno('Erro ao montar o gráfico de assinaturas')


@analytics_bp.route('/reports/export', methods=['GET'])
@jwt_required()
def export_report():
    """Exportar dados para relatório"""
    try:
        report_type = request.args.get('type', 'documents')
        format_type = request.args.get('format', 'json')
        
        if report_type == 'documents':
            query = Document.accessible_to(current_user)
            documents = query.order_by(desc(Document.uploaded_at)).all()
            export_data = [doc.to_dict() for doc in documents]
            
        elif report_type == 'audit_log':
            query = AuditLog.query
            
            if not current_user.has_permission('manage_users'):
                owned = db.session.query(Document.id).filter_by(uploaded_by=current_user.id)
                query = query.filter(AuditLog.document_id.in_(owned))
            
            logs = query.order_by(desc(AuditLog.timestamp)).limit(1000).all()
            export_data = [log.to_dict() for log in logs]
            
        else:
            return jsonify({
                'success': False,
                'message': 'Tipo inválido'
            }), 400
        
        return jsonify({
            'success': True,
            'data': {
                'report_type': report_type,
                'format': format_type,
                'generated_at': datetime.utcnow().isoformat(),
                'records_count': len(export_data),
                'exported_by': current_user.email,
                'data': export_data
            }
        }), 200
        
    except Exception:
        return erro_interno('Erro ao exportar o relatório')
