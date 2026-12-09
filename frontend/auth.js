/**
 * Sistema de Autenticação JWT para PDF Manager
 * Integrado com Flask Backend
 */

const isLocalFrontend = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname) &&
    ['3000', '5500'].includes(location.port);
const PDF_API_BASE = isLocalFrontend ? `${location.protocol}//${location.hostname}:5000/api` : '/api';

class AuthManager {
    constructor() {
        this.baseURL = PDF_API_BASE;
        this.token = null;
        this.user = null;
        this.pendingRefresh = null;
        for (const key of ['access_token', 'refresh_token', 'user']) localStorage.removeItem(key);
    }

    async login(email, password) {
        try {
            const response = await fetch(`${this.baseURL}/auth/login`, {
                method: 'POST',
                credentials: 'include',
                headers: { 'Content-Type': 'application/json', 'X-Use-Session-Cookie': '1' },
                body: JSON.stringify({ 
                    email: email.toLowerCase().trim(), 
                    password 
                })
            });

            const data = await response.json();

            // ✅ CORREÇÃO: Backend retorna tokens na raiz, não em data.data.tokens
            if (response.ok) {
                this.token = data.access_token;
                this.user = data.user;

                console.log('✅ Login successful:', this.user.name);
                return { success: true, user: this.user };
            } else {
                return { 
                    success: false, 
                    message: data.error || 'Falha no login' 
                };
            }

        } catch (error) {
            console.error('❌ Login error:', error);
            return { 
                success: false, 
                message: 'Erro de conexão com o servidor' 
            };
        }
    }

    refreshAccessToken() {
        if (this.pendingRefresh) return this.pendingRefresh;
        const refresh = () => this.refreshFromCookie();
        const job = navigator.locks ? navigator.locks.request('pdf-manager-refresh', refresh) : refresh();
        this.pendingRefresh = job.finally(() => { this.pendingRefresh = null; });
        return this.pendingRefresh;
    }

    async refreshFromCookie() {
        const csrfCookie = document.cookie.split('; ').find(cookie => cookie.startsWith('csrf_refresh_token='));
        if (!csrfCookie) return false;
        try {
            const response = await fetch(`${this.baseURL}/auth/refresh`, {
                method: 'POST',
                credentials: 'include',
                headers: { 'X-CSRF-TOKEN': csrfCookie.slice('csrf_refresh_token='.length) }
            });
            if (response.ok) {
                const data = await response.json();
                this.token = data.access_token;
                this.user = data.user;
                return true;
            }
        } catch (error) {
            console.error('Falha ao renovar a sessão:', error);
        }
        return false;
    }

    async fetchWithAuth(url, options = {}) {
        if (!this.token) {
            throw new Error('Não autenticado');
        }

        const requestOptions = {
            ...options,
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${this.token}`,
                ...options.headers
            }
        };

        let response = await fetch(url, requestOptions);

        // Se token expirou (401), tentar renovar
        if (response.status === 401) {
            console.log('⚠️ Token expirado, tentando renovar...');
            const refreshed = await this.refreshAccessToken();
            
            if (refreshed) {
                // Tentar novamente com novo token
                requestOptions.headers['Authorization'] = `Bearer ${this.token}`;
                response = await fetch(url, requestOptions);
            } else {
                throw new Error('Sessão expirada. Faça login novamente.');
            }
        }

        return response;
    }

    async logout() {
        try {
            const response = await this.fetchWithAuth(`${this.baseURL}/auth/logout`, {
                method: 'POST', credentials: 'include'
            });
            if (!response.ok) throw new Error('Não foi possível encerrar a sessão.');
        } catch (error) {
            showToast(error.message, 'error');
            return;
        }
        this.token = null;
        this.user = null;
        window.location.reload();
    }

    isAuthenticated() {
        return !!this.token && !!this.user;
    }

    hasRole(role) {
        return this.user && this.user.role === role;
    }

    hasPermission(permission) {
        if (!this.user) return false;
        
        const permissions = {
            'admin': ['create', 'read', 'update', 'delete', 'manage_users'],
            'user': ['create', 'read', 'update'],
            'viewer': ['read']
        };
        
        return permissions[this.user.role]?.includes(permission) || false;
    }

    getAuthHeaders() {
        return {
            'Content-Type': 'application/json',
            'Authorization': `Bearer ${this.token}`
        };
    }

    getUserInfo() {
        return this.user;
    }

    // ✅ NOVO: Método para verificar se usuário é admin
    isAdmin() {
        return this.hasRole('admin');
    }

    // ✅ NOVO: Método para pegar apenas o token
    getToken() {
        return this.token;
    }
}

// Instância global do AuthManager
const auth = new AuthManager();

// ✅ Configurar interceptador para requests automáticos
window.fetchAuth = async (url, options = {}) => {
    return auth.fetchWithAuth(url, options);
};

// ========== FUNÇÕES UTILITÁRIAS ==========

function showToast(message, type = 'info') {
    // Criar container se não existir
    let container = document.getElementById('toastContainer');
    if (!container) {
        container = document.createElement('div');
        container.id = 'toastContainer';
        container.style.cssText = 'position:fixed;top:20px;right:20px;z-index:10000;';
        document.body.appendChild(container);
    }

    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.style.cssText = `
        padding: 15px 20px;
        margin-bottom: 10px;
        border-radius: 8px;
        background: ${type === 'success' ? '#4CAF50' : type === 'error' ? '#f44336' : '#2196F3'};
        color: white;
        box-shadow: 0 4px 6px rgba(0,0,0,0.1);
        opacity: 0;
        transition: opacity 0.3s;
    `;
    toast.textContent = message;

    container.appendChild(toast);

    // Animação de entrada
    setTimeout(() => {
        toast.style.opacity = '1';
    }, 100);

    // Remover após 3 segundos
    setTimeout(() => {
        toast.style.opacity = '0';
        setTimeout(() => toast.remove(), 300);
    }, 3000);
}

// Texto vindo da API (título, autor, nome de arquivo...) entra no HTML montado
// com template string: sem escapar, um título com <img onerror=...> rodaria no
// navegador de quem abrisse a lista, com acesso ao token no localStorage.
function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

// ========== INICIALIZAÇÃO ==========

document.addEventListener('DOMContentLoaded', async function() {
    const loginForm = document.getElementById('loginForm');
    const logoutBtn = document.getElementById('logoutBtn');

    // Login form
    if (loginForm) {
        loginForm.addEventListener('submit', async (e) => {
            e.preventDefault();

            const email = document.getElementById('loginEmail').value;
            const password = document.getElementById('loginPassword').value;
            const errorDiv = document.getElementById('loginError');
            const submitBtn = loginForm.querySelector('button[type="submit"]');

            if (!email || !password) {
                errorDiv.textContent = 'Email e senha são obrigatórios';
                return;
            }

            // Desabilitar botão durante login
            submitBtn.disabled = true;
            submitBtn.textContent = 'Entrando...';
            errorDiv.textContent = '';

            const result = await auth.login(email, password);

            if (result.success) {
                document.getElementById('loginModal').style.display = 'none';
                initializeApp();
                showToast(`Bem-vindo, ${result.user.name}!`, 'success');
            } else {
                errorDiv.textContent = result.message;
                submitBtn.disabled = false;
                submitBtn.textContent = 'Entrar';
            }
        });
    }

    // Logout button
    if (logoutBtn) {
        logoutBtn.addEventListener('click', () => {
            if (confirm('Deseja realmente sair?')) {
                auth.logout();
            }
        });
    }

    // Verificar autenticação inicial
    if (!auth.isAuthenticated() && !await auth.refreshAccessToken()) {
        showLoginModal();
    } else {
        initializeApp();
    }
});

function showLoginModal() {
    const loadingScreen = document.getElementById('loadingScreen');
    const loginModal = document.getElementById('loginModal');
    const appContainer = document.getElementById('appContainer');

    if (loadingScreen) loadingScreen.style.display = 'none';
    if (loginModal) loginModal.style.display = 'flex';
    if (appContainer) appContainer.style.display = 'none';
}

function initializeApp() {
    const loadingScreen = document.getElementById('loadingScreen');
    const loginModal = document.getElementById('loginModal');
    const appContainer = document.getElementById('appContainer');

    if (loadingScreen) loadingScreen.style.display = 'none';
    if (loginModal) loginModal.style.display = 'none';
    if (appContainer) appContainer.style.display = 'block';

    if (typeof setupApp === 'function') setupApp();
    updateUserInfo();
    
    // Carregar dashboard se a função existir
    if (typeof loadDashboard === 'function') {
        loadDashboard();
    }
}

function updateUserInfo() {
    const user = auth.getUserInfo();
    const userInfoDiv = document.getElementById('userInfo');

    if (user && userInfoDiv) {
        userInfoDiv.innerHTML = `
            <div class="user-avatar">${escapeHtml(user.name.charAt(0).toUpperCase())}</div>
            <div class="user-details">
                <div class="user-name">${escapeHtml(user.name)}</div>
                <div class="user-role">${escapeHtml(user.role.toUpperCase())}</div>
            </div>
        `;

        // Mostrar menu de usuários apenas para admins
        const usersNav = document.getElementById('usersNav');
        if (usersNav) {
            usersNav.style.display = auth.hasRole('admin') ? 'block' : 'none';
        }
    }
}

// ✅ Exportar auth para ser usado em outros scripts
window.auth = auth;
window.showToast = showToast;
