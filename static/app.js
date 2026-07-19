// =============================================================================
// VARIABLES GLOBALES Y CONFIGURACIÓN
// =============================================================================
let currentProjectId = null;
let currentProjectData = null;
let logEventSource = null;
let downloadPollInterval = null;  // Intervalo de polling del progreso de descarga
let timelineZoom = 30; // Píxeles por segundo por defecto

// Mapeo de carriles (Track Lanes) según VB-ENG-005
const LANES_MAP = {
    'lane-v2': 2,   // Video Track 2: Subtítulos
    'lane-v1': 1,   // Video Track 1: B-Roll
    'lane-a1': -1,  // Audio Track 1: Narración/Voz off
    'lane-a2': -2,  // Audio Track 2: Música
    'lane-a3': -3   // Audio Track 3: Foley/SFX
};

// =============================================================================
// CARGA INICIAL Y NAVEGACIÓN
// =============================================================================
document.addEventListener('DOMContentLoaded', () => {
    loadProjects();
    setupEventListeners();
});

function setupEventListeners() {
    // Modal de Creación
    document.getElementById('btn-open-create-modal').addEventListener('click', openCreateModal);
    document.getElementById('btn-close-modal').addEventListener('click', closeCreateModal);
    document.getElementById('btn-cancel-modal').addEventListener('click', closeCreateModal);
    document.getElementById('create-project-form').addEventListener('submit', handleCreateProject);

    // Modal de Configuración de Proveedores IA
    document.getElementById('btn-open-settings-modal').addEventListener('click', openSettingsModal);
    document.getElementById('btn-close-settings-modal').addEventListener('click', closeSettingsModal);
    document.getElementById('btn-cancel-settings-modal').addEventListener('click', closeSettingsModal);
    document.getElementById('settings-form').addEventListener('submit', handleSaveSettings);

    // Entrada de Radio en Modal (Cambio de etiquetas/placeholder)
    const radioInputs = document.querySelectorAll('input[name="input_type"]');
    radioInputs.forEach(input => {
        input.addEventListener('change', (e) => {
            const label = document.getElementById('input-text-label');
            const textarea = document.getElementById('create-input-text');
            if (e.target.value === 'script') {
                label.innerText = 'Escribe o pega tu guion estructurado (.txt)';
                textarea.placeholder = 'Escena 1:\n[Narrador] Bienvenidos a la exploración de Starlink...\n[Visual] Satélites en órbita...';
            } else {
                label.innerText = 'Describe tu idea para el video';
                textarea.placeholder = 'Ej. Un video explicativo sobre satélites Starlink orbitando la Tierra en caravana...';
            }
        });
    });

    // Navegación de Workspace a Dashboard
    document.getElementById('btn-back-dashboard').addEventListener('click', () => {
        closeSSE();
        currentProjectId = null;
        currentProjectData = null;
        document.getElementById('workspace-view').classList.add('hidden');
        document.getElementById('dashboard-view').classList.remove('hidden');
        loadProjects();
    });

    // Paneles Laterales de Pipeline
    document.getElementById('btn-show-run-panel').addEventListener('click', () => {
        document.getElementById('pipeline-control-panel').classList.toggle('hidden');
    });
    document.getElementById('btn-close-run-panel').addEventListener('click', () => {
        document.getElementById('pipeline-control-panel').classList.add('hidden');
    });

    // Formulario de Ejecución del Pipeline
    document.getElementById('run-pipeline-form').addEventListener('submit', handleRunPipeline);

    // Botón de Descarga XML
    document.getElementById('btn-download-xml').addEventListener('click', handleDownloadExport);

    // Botón de Re-exportación rápida
    document.getElementById('btn-re-export').addEventListener('click', handleReExport);

    // Manejo de Pestañas (Tabs)
    const tabBtns = document.querySelectorAll('.tab-btn');
    tabBtns.forEach(btn => {
        btn.addEventListener('click', (e) => {
            tabBtns.forEach(b => b.classList.remove('active'));
            document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
            
            const targetTab = btn.getAttribute('data-tab');
            btn.classList.add('active');
            document.getElementById(targetTab).classList.add('active');
            
            if (targetTab === 'tab-timeline') {
                renderTimeline();
            }
        });
    });

    // Zoom del Timeline
    const zoomSlider = document.getElementById('timeline-zoom-slider');
    zoomSlider.addEventListener('input', (e) => {
        // Mapeo logarítmico para zoom cómodo
        timelineZoom = parseFloat(e.target.value) * 8;
        renderTimeline();
    });

    // Toggle de terminal/consola
    document.getElementById('btn-toggle-console').addEventListener('click', (e) => {
        const term = document.getElementById('terminal-output');
        const icon = e.currentTarget.querySelector('i');
        if (term.style.display === 'none') {
            term.style.display = 'block';
            icon.className = 'fa-solid fa-chevron-up';
        } else {
            term.style.display = 'none';
            icon.className = 'fa-solid fa-chevron-down';
        }
    });
}

// =============================================================================
// UTILIDADES GLOBALES
// =============================================================================

/**
 * Muestra un toast/snackbar no bloqueante en la esquina inferior derecha.
 * @param {string} message - Texto a mostrar
 * @param {'success'|'warning'|'error'|'info'} type - Tipo visual
 * @param {number} durationMs - Duración en ms antes de ocultarse (default 3500)
 */
function showToast(message, type = 'info', durationMs = 3500) {
    // Crear contenedor de toasts si no existe
    let container = document.getElementById('toast-container');
    if (!container) {
        container = document.createElement('div');
        container.id = 'toast-container';
        document.body.appendChild(container);
    }

    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.innerHTML = `<span>${message}</span>`;

    container.appendChild(toast);

    // Forzar reflow para activar la animación CSS
    requestAnimationFrame(() => toast.classList.add('visible'));

    setTimeout(() => {
        toast.classList.remove('visible');
        toast.addEventListener('transitionend', () => toast.remove(), { once: true });
    }, durationMs);
}

// =============================================================================
// LLAMADAS A LA API - GESTIÓN DE PROYECTOS
// =============================================================================

async function loadProjects() {
    const grid = document.getElementById('projects-grid');
    try {
        const res = await fetch('/api/projects');
        const projects = await res.json();
        
        if (projects.length === 0) {
            grid.innerHTML = `
                <div class="empty-state">
                    <i class="fa-solid fa-folder-open"></i>
                    <p>No tienes producciones inicializadas todavía.</p>
                </div>
            `;
            return;
        }

        grid.innerHTML = '';
        projects.forEach(p => {
            const card = document.createElement('div');
            card.className = 'project-card glass';
            card.innerHTML = `
                <div class="project-card-header">
                    <span class="badge">${p.profile}</span>
                    <span class="badge badge-outline">${p.aspect_ratio}</span>
                </div>
                <h3>${p.name}</h3>
                <p style="font-size: 0.85rem; color: var(--text-secondary);">Estado actual: <strong style="color: var(--accent-purple);">${p.state}</strong></p>
                <div class="project-card-info">
                    <span><i class="fa-solid fa-calendar-days"></i> ${new Date(p.created_at).toLocaleDateString()}</span>
                    <span><i class="fa-solid fa-gauge"></i> ${p.frame_rate} fps</span>
                    ${p.is_running ? '<span style="color: var(--color-warning);"><i class="fa-solid fa-spinner fa-spin"></i> Ejecutando...</span>' : ''}
                </div>
            `;
            card.addEventListener('click', () => loadProjectWorkspace(p.project_id));
            grid.appendChild(card);
        });
    } catch (err) {
        grid.innerHTML = `<div class="empty-state" style="color: var(--color-danger);"><i class="fa-solid fa-triangle-exclamation"></i> Error al cargar producciones.</div>`;
    }
}

function openCreateModal() {
    document.getElementById('create-modal').classList.remove('hidden');
}

function closeCreateModal() {
    document.getElementById('create-modal').classList.add('hidden');
    document.getElementById('create-project-form').reset();
}

async function handleCreateProject(e) {
    e.preventDefault();
    const name = document.getElementById('create-name').value;
    const profile = document.getElementById('create-profile').value;
    const aspect_ratio = document.getElementById('create-ratio').value;
    const frame_rate = parseFloat(document.getElementById('create-fps').value);
    const input_type = document.querySelector('input[name="input_type"]:checked').value;
    const input_text = document.getElementById('create-input-text').value;

    try {
        const res = await fetch('/api/projects', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name, aspect_ratio, frame_rate, profile, input_type, input_text })
        });
        
        if (!res.ok) {
            const data = await res.json();
            alert(`Error: ${data.detail || 'Fallo al inicializar'}`);
            return;
        }

        const project = await res.json();
        closeCreateModal();
        loadProjectWorkspace(project.project_id);
    } catch (err) {
        alert('Error de conexión al servidor.');
    }
}

// =============================================================================
// CARGA Y RENDERIZADO DEL WORKSPACE
// =============================================================================
async function loadProjectWorkspace(projectId) {
    currentProjectId = projectId;
    
    // Cambiar vista de pantalla
    document.getElementById('dashboard-view').classList.add('hidden');
    document.getElementById('workspace-view').classList.remove('hidden');
    
    // Ocultar paneles de ejecución y descarga por defecto
    document.getElementById('pipeline-control-panel').classList.add('hidden');
    document.getElementById('live-console-card').classList.add('hidden');
    document.getElementById('btn-download-xml').classList.add('hidden');
    document.getElementById('btn-re-export').classList.add('hidden');
    // Cerrar panel de reencuadre al cambiar de proyecto
    document.getElementById('reframe-editor-panel').classList.add('hidden');
    reframeState.clipId = null;
    // Limpiar caché de miniaturas al cambiar de proyecto
    Object.keys(thumbnailCache).forEach(k => delete thumbnailCache[k]);

    await refreshProjectDetails();
}

async function refreshProjectDetails() {
    if (!currentProjectId) return;

    try {
        const res = await fetch(`/api/projects/${currentProjectId}`);
        if (!res.ok) throw new Error('No se pudo cargar el proyecto.');
        
        const data = await res.json();
        currentProjectData = data;

        // Actualizar Cabecera de Datos
        document.getElementById('proj-title-display').innerText = data.metadata.name;
        document.getElementById('proj-badge-profile').innerText = data.metadata.project_profile;
        document.getElementById('proj-badge-ratio').innerText = data.metadata.aspect_ratio;
        
        const stateBadge = document.getElementById('proj-badge-state');
        stateBadge.innerText = data.metadata.current_state;
        updateBadgeColor(stateBadge, data.metadata.current_state);

        // Habilitar descarga si ya fue exportado anteriormente
        const hasExport = data.journal.some(j => j.event_type === 'ExportationCompleted');
        if (hasExport) {
            document.getElementById('btn-download-xml').classList.remove('hidden');
        }

        // Mostrar botón de re-exportación si el timeline ya fue ensamblado
        const hasTimeline = data.journal.some(j => j.event_type === 'TimelineModelCreated');
        if (hasTimeline) {
            document.getElementById('btn-re-export').classList.remove('hidden');
        } else {
            document.getElementById('btn-re-export').classList.add('hidden');
        }

        // Actualizar Stepper del Pipeline
        updatePipelineStepper(data.journal, data.is_running);

        // Renderizar vistas según pestaña activa
        const activeTabBtn = document.querySelector('.tab-btn.active');
        const activeTabId = activeTabBtn ? activeTabBtn.getAttribute('data-tab') : 'tab-timeline';
        
        if (activeTabId === 'tab-timeline') {
            renderTimeline();
        }
        renderStoryboard();
        renderJournalTable();

        // Si se está ejecutando actualmente, conectar con el canal de logs en vivo
        if (data.is_running) {
            connectSSE();
        }

    } catch (err) {
        console.error(err);
        alert('Error al sincronizar datos del workspace.');
    }
}

function updateBadgeColor(el, state) {
    el.className = 'badge'; // reset
    if (state === 'IDEA') el.classList.add('badge-outline');
    else if (state === 'PREPARATION') el.classList.add('badge-warning');
    else if (state === 'PRODUCTION') el.classList.add('badge-danger');
    else if (state === 'EDIT') el.classList.add('badge-success');
    else el.classList.add('badge-success');
}

// =============================================================================
// EJECUCIÓN DEL PIPELINE Y SSE LOGS
// =============================================================================
async function handleRunPipeline(e) {
    e.preventDefault();
    if (!currentProjectId) return;

    // Guard: evitar doble ejecución si el pipeline ya corre
    if (currentProjectData && currentProjectData.is_running) {
        showToast('⚠️ El pipeline ya está en ejecución para este proyecto.', 'warning');
        document.getElementById('pipeline-control-panel').classList.add('hidden');
        return;
    }

    const options = {
        resume: document.getElementById('run-resume').checked,
        skip_search: document.getElementById('run-skip-search').checked,
        skip_ai: document.getElementById('run-skip-ai').checked,
        skip_download: document.getElementById('run-skip-download').checked,
        no_captions: document.getElementById('run-no-captions').checked,
        export: document.getElementById('run-export').value,
        target_os: document.getElementById('run-target-os').value,
        omit_spatial: document.getElementById('run-omit-spatial').checked
    };

    try {
        const res = await fetch(`/api/projects/${currentProjectId}/run`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(options)
        });

        if (!res.ok) {
            const data = await res.json();
            alert(`Error: ${data.detail}`);
            return;
        }

        // Ocultar panel de control y conectar logs
        document.getElementById('pipeline-control-panel').classList.add('hidden');
        connectSSE();
    } catch (err) {
        alert('Fallo de conexión al enviar ejecución.');
    }
}

// =============================================================================
// BARRA DE PROGRESO DE DESCARGAS (polling en tiempo real)
// =============================================================================

/**
 * Inicia el polling del progreso de descarga cada 1.5s mientras el pipeline corre.
 */
function startDownloadPolling() {
    stopDownloadPolling();  // limpiar intervalo previo
    fetchDownloadProgress();  // llamada inmediata
    downloadPollInterval = setInterval(fetchDownloadProgress, 1500);
}

/**
 * Detiene el polling del progreso de descarga.
 */
function stopDownloadPolling() {
    if (downloadPollInterval) {
        clearInterval(downloadPollInterval);
        downloadPollInterval = null;
    }
}

/**
 * Consulta el endpoint de progreso y actualiza la barra visual.
 */
async function fetchDownloadProgress() {
    if (!currentProjectId) return;
    try {
        const res = await fetch(`/api/projects/${currentProjectId}/download-progress`);
        if (!res.ok) return;
        const data = await res.json();
        renderDownloadProgress(data);
    } catch (err) {
        // Silencioso: el polling falla cuando el backend reinicia, no es crítico
    }
}

/**
 * Renderiza la barra de progreso con los datos del endpoint.
 */
function renderDownloadProgress(data) {
    const card = document.getElementById('download-progress-card');
    const bar = document.getElementById('download-progress-bar');
    const percentLabel = document.getElementById('download-progress-percent');
    const statusText = document.getElementById('download-progress-status');

    // Si no hay videos que descargar (total=0), ocultar la tarjeta
    if (data.total === 0) {
        card.classList.add('hidden');
        return;
    }
    card.classList.remove('hidden');

    // Actualizar barra y porcentaje
    const pct = data.progress;
    bar.style.width = pct + '%';
    percentLabel.textContent = pct + '%';

    // Clases de estado visual
    bar.classList.remove('done', 'has-errors');
    if (pct >= 100) {
        bar.classList.add(data.failed > 0 ? 'has-errors' : 'done');
    }

    // Stats numéricos
    document.getElementById('dl-completed').textContent = data.completed;
    document.getElementById('dl-in-progress').textContent = data.in_progress;
    document.getElementById('dl-pending').textContent = data.pending;
    document.getElementById('dl-failed').textContent = data.failed;
    document.getElementById('dl-total').textContent = data.total;

    // Texto de estado
    statusText.classList.remove('active', 'complete');
    if (data.is_downloading) {
        statusText.classList.add('active');
        if (data.in_progress > 0) {
            statusText.innerHTML = `<i class="fa-solid fa-arrow-down fa-bounce"></i> Descargando video ${data.completed + data.in_progress} de ${data.total}...`;
        } else {
            statusText.innerHTML = `<i class="fa-solid fa-hourglass-half"></i> ${data.pending} video(s) en cola esperando descarga...`;
        }
    } else if (pct >= 100) {
        statusText.classList.add('complete');
        if (data.failed > 0) {
            statusText.innerHTML = `<i class="fa-solid fa-circle-check"></i> Descarga finalizada: ${data.completed} OK, ${data.failed} fallido(s) de ${data.total}.`;
        } else {
            statusText.innerHTML = `<i class="fa-solid fa-circle-check"></i> ¡Todos los ${data.completed} video(s) descargados correctamente!`;
        }
    } else {
        statusText.textContent = 'Esperando etapa de descarga...';
    }
}

function connectSSE() {

    const consoleCard = document.getElementById('live-console-card');
    const term = document.getElementById('terminal-output');
    consoleCard.classList.remove('hidden');
    term.innerHTML = '<span style="color: var(--text-muted);">[Sistema] Conectando canal de logs en vivo...</span>\n';

    // Iniciar polling de progreso de descargas junto con los logs
    startDownloadPolling();

    logEventSource = new EventSource(`/api/projects/${currentProjectId}/logs`);

    logEventSource.onmessage = (event) => {
        const logLine = event.data;
        
        // Agregar línea a la consola terminal
        const span = document.createElement('span');
        span.innerText = logLine + '\n';
        
        // Aplicar colores semánticos a las líneas de salida
        if (logLine.includes('[Error') || logLine.includes('Error') || logLine.includes('violada:')) {
            span.style.color = 'var(--color-danger)';
        } else if (logLine.includes('[Sistema]') || logLine.includes('[VisualBrian]')) {
            span.style.color = '#818cf8'; // Indigo suave
        } else if (logLine.includes('EXITOSA') || logLine.includes('completado') || logLine.includes('finalizada')) {
            span.style.color = 'var(--color-success)';
        } else if (logLine.includes('WARNING') || logLine.includes('Advertencia') || logLine.includes('reducido')) {
            span.style.color = 'var(--color-warning)';
        }

        term.appendChild(span);
        term.scrollTop = term.scrollHeight; // Auto scroll

        // Procesamiento en tiempo real de logs para actualizar el Stepper del pipeline
        detectStepperUpdatesFromLogs(logLine);

        // Detectar si finalizó el proceso
        if (logLine.includes('Fin del log de ejecución.')) {
            closeSSE();
            setTimeout(refreshProjectDetails, 1000); // Dar un segundo a que persistan cambios
        }
    };

    logEventSource.onerror = () => {
        closeSSE();
        const span = document.createElement('span');
        span.innerText = '[Sistema] Conexión de logs cerrada o completada.\n';
        span.style.color = 'var(--text-muted)';
        term.appendChild(span);
        term.scrollTop = term.scrollHeight;
        refreshProjectDetails();
    };
}

function closeSSE() {
    if (logEventSource) {
        logEventSource.close();
        logEventSource = null;
    }
    // Detener el polling de progreso de descargas
    stopDownloadPolling();
}

// =============================================================================
// REPRESENTACIÓN VISUAL DE COMPONENTES
// =============================================================================

// Stepper del pipeline
function updatePipelineStepper(journal, isRunning) {
    const steps = ['narrative', 'storyboard', 'search', 'download', 'timeline', 'export'];
    
    // Resetear clases de pasos y líneas
    steps.forEach(s => {
        const stepEl = document.querySelector(`.tracker-step[data-step="${s}"]`);
        if (stepEl) stepEl.className = `tracker-step[data-step="${s}"] tracker-step`;
    });
    
    const lines = document.querySelectorAll('.tracker-line');
    lines.forEach(l => l.className = 'tracker-line');

    // Mapear eventos del diario a los pasos
    const eventsSet = new Set(journal.map(j => j.event_type));
    
    let activeIndex = -1;
    let completedSteps = [];

    // Lógica secuencial
    if (eventsSet.has('NarrativeProcessingCompleted')) {
        completedSteps.push('narrative');
    } else if (isRunning || eventsSet.has('NarrativeProcessingStarted')) {
        activeIndex = 0;
    }

    if (eventsSet.has('StoryboardGenerationCompleted')) {
        completedSteps.push('storyboard');
    } else if (activeIndex === -1 && (isRunning || eventsSet.has('StoryboardGenerationStarted'))) {
        activeIndex = 1;
    }

    if (eventsSet.has('ResourceSelected') || eventsSet.has('SearchCompleted')) {
        completedSteps.push('search');
    } else if (activeIndex === -1 && isRunning) {
        // Si no hay eventos de búsqueda pero el pipeline corre y narrative/storyboard terminaron
        activeIndex = 2;
    }

    // Si los assets en DB ya no están en PENDING y hay descargas válidas
    const hasDownloads = journal.some(j => j.event_type === 'VideoDescargado');
    if (hasDownloads) {
        completedSteps.push('download');
    } else if (activeIndex === -1 && isRunning && completedSteps.includes('search')) {
        activeIndex = 3;
    }

    if (eventsSet.has('TimelineModelCreated')) {
        completedSteps.push('timeline');
    } else if (activeIndex === -1 && isRunning && completedSteps.includes('download')) {
        activeIndex = 4;
    }

    if (eventsSet.has('ExportationCompleted')) {
        completedSteps.push('export');
    } else if (activeIndex === -1 && isRunning && completedSteps.includes('timeline')) {
        activeIndex = 5;
    }

    // Aplicar estilos correspondientes
    steps.forEach((s, idx) => {
        const stepEl = document.querySelector(`.tracker-step[data-step="${s}"]`);
        if (!stepEl) return;

        if (completedSteps.includes(s)) {
            stepEl.classList.add('completed');
            // Completar la línea conectada
            if (idx < steps.length - 1) {
                const line = stepEl.nextElementSibling;
                if (line && line.classList.contains('tracker-line')) line.classList.add('completed');
            }
        } else if (idx === activeIndex) {
            stepEl.classList.add('active');
            if (idx < steps.length - 1) {
                const line = stepEl.nextElementSibling;
                if (line && line.classList.contains('tracker-line')) line.classList.add('active');
            }
        }
    });
}

function detectStepperUpdatesFromLogs(line) {
    const steps = [
        { key: '[Narrative]', step: 'narrative' },
        { key: '[Visual]', step: 'storyboard' },
        { key: '[Search]', step: 'search' },
        { key: 'Procesando asset', step: 'download' },
        { key: '[Timeline]', step: 'timeline' },
        { key: '[Export]', step: 'export' }
    ];

    steps.forEach(item => {
        if (line.includes(item.key)) {
            // Limpiar activo previo y activar este paso
            document.querySelectorAll('.tracker-step').forEach(s => s.classList.remove('active'));
            document.querySelectorAll('.tracker-line').forEach(l => l.classList.remove('active'));
            
            const stepEl = document.querySelector(`.tracker-step[data-step="${item.step}"]`);
            if (stepEl) {
                stepEl.classList.add('active');
                const nextLine = stepEl.nextElementSibling;
                if (nextLine && nextLine.classList.contains('tracker-line')) nextLine.classList.add('active');
            }
        }
    });
}

// RENDERIZADO DE LA LÍNEA DE TIEMPO
function renderTimeline() {
    if (!currentProjectData) return;

    const clips = currentProjectData.clips;
    const assets = currentProjectData.assets;
    
    // Limpiar carriles
    Object.keys(LANES_MAP).forEach(id => {
        document.getElementById(id).innerHTML = '';
    });

    if (clips.length === 0) {
        Object.keys(LANES_MAP).forEach(id => {
            document.getElementById(id).innerHTML = `
                <div class="empty-state" style="padding: 10px; font-size: 0.8rem;">
                    Sin clips compilados en esta pista.
                </div>
            `;
        });
        document.getElementById('timeline-ruler').innerHTML = '';
        return;
    }

    // Encontrar duración máxima del timeline para la regla
    let maxTime = 10; // Duración base por defecto
    clips.forEach(c => {
        if (c.timeline_end > maxTime) maxTime = c.timeline_end;
    });

    // Mapear los assets para buscar detalles físicos (ej. placeholders)
    const assetsMap = {};
    assets.forEach(a => {
        assetsMap[a.asset_id] = a;
    });

    // Renderizar cada clip
    clips.forEach(clip => {
        const laneId = Object.keys(LANES_MAP).find(key => LANES_MAP[key] === clip.track_lane);
        if (!laneId) return;

        const laneRow = document.getElementById(laneId);
        
        // Calcular posiciones físicas horizontales
        const leftPos = clip.timeline_start * timelineZoom;
        const widthSize = (clip.timeline_end - clip.timeline_start) * timelineZoom;

        // Crear bloque
        const clipEl = document.createElement('div');
        clipEl.className = 'timeline-clip-item';
        clipEl.dataset.clipId = clip.clip_id; // para reidentificación post-refresh
        
        // Clases especiales de placeholders
        if (clip.asset_id.startsWith('PLACEHOLDER:')) {
            clipEl.classList.add('placeholder');
        }

        // Título del clip
        let clipTitle = clip.asset_id;
        if (clip.track_lane === 2) {
            // Si es pista de subtítulo, mostrar texto del clip
            clipTitle = `"${clip.clip_id.split('-').pop()}"`; // Texto o ID corto
        } else {
            const assetObj = assetsMap[clip.asset_id];
            if (assetObj) {
                // Nombre limpio de archivo o ID
                const parts = assetObj.file_path.split(/[\\/]/);
                clipTitle = parts[parts.length - 1] || clip.asset_id;
            }
        }

        // Badge [R] para clips V1 con reencuadre personalizado
        const hasCustomReframe = clip.track_lane === 1 && clip.position_offset_x !== 0;
        if (hasCustomReframe) {
            clipEl.classList.add('reframed');
        }

        clipEl.style.left = `${leftPos}px`;
        clipEl.style.width = `${widthSize}px`;
        
        // Contenido textual
        const reframeBadge = hasCustomReframe
            ? `<span class="clip-reframe-badge" title="Reencuadre personalizado aplicado">R</span>`
            : '';
        clipEl.innerHTML = `
            ${reframeBadge}
            <span style="white-space: nowrap; overflow: hidden; text-overflow: ellipsis;" title="${clipTitle}">${clipTitle}</span>
            <span class="clip-time-label">${clip.timeline_start.toFixed(1)}s - ${clip.timeline_end.toFixed(1)}s (In: ${clip.clip_in.toFixed(1)}s)</span>
        `;
        
        // Agregar descripción detallada al pasar el ratón (Tooltip nativo)
        const offsetLabel = hasCustomReframe ? ` [Reencuadrado: x=${clip.position_offset_x}]` : '';
        clipEl.title = `ID del Clip: ${clip.clip_id}\nAsset: ${clip.asset_id}\nRango: ${clip.timeline_start.toFixed(2)}s a ${clip.timeline_end.toFixed(2)}s\nCorte No-Destructivo:\n  In: ${clip.clip_in.toFixed(2)}s\n  Out: ${clip.clip_out.toFixed(2)}s\nEscala: ${clip.scale_factor.toFixed(3)}\nPosición X: ${clip.position_offset_x}${offsetLabel}\nPosición Y: ${clip.position_offset_y}`;

        // Si es clip de B-Roll (V1), hacerlo clicable para abrir el panel de reencuadre
        if (clip.track_lane === 1) {
            clipEl.addEventListener('click', () => openReframePanel(clip));

            // Cargar miniatura en background si el asset no es sintético
            const assetObj = assetsMap[clip.asset_id];
            const isSynthetic = !assetObj || clip.asset_id.startsWith('PLACEHOLDER:');
            if (!isSynthetic) {
                loadClipThumbnail(clipEl, clip.asset_id);
            }
        }

        laneRow.appendChild(clipEl);
    });

    // Sincronizar el panel de reencuadre si estaba abierto y el clip sigue existiendo
    if (reframeState.clipId) {
        const activeClip = clips.find(c => c.clip_id === reframeState.clipId);
        if (activeClip) {
            // openReframePanel volverá a resaltar el clip en el DOM y actualizar los inputs con la metadata fresca
            openReframePanel(activeClip);
        } else {
            closeReframePanel();
        }
    }

    // Renderizar Regla de Tiempos
    renderTimelineRuler(maxTime);
}

function renderTimelineRuler(totalDuration) {
    const ruler = document.getElementById('timeline-ruler');
    ruler.innerHTML = '';
    
    // Ticks cada 2 segundos o 5 segundos según el tamaño del timeline
    const interval = totalDuration > 60 ? 10 : (totalDuration > 30 ? 5 : 2);
    
    for (let time = 0; time <= totalDuration + interval; time += interval) {
        const tick = document.createElement('div');
        tick.className = 'ruler-tick';
        tick.style.left = `${time * timelineZoom}px`;
        tick.innerHTML = `<span>${time}s</span>`;
        ruler.appendChild(tick);
    }
}

// RENDERIZADO DEL STORYBOARD
function renderStoryboard() {
    const grid = document.getElementById('storyboard-grid');
    if (!currentProjectData || currentProjectData.blocks.length === 0) {
        grid.innerHTML = `
            <div class="empty-state">
                <i class="fa-solid fa-images"></i>
                <p>No se han generado bloques del storyboard. Ejecuta la etapa narrativa primero.</p>
            </div>
        `;
        return;
    }

    grid.innerHTML = '';
    
    // Mapear los conceptos por bloque
    const blockConceptsMap = {};
    currentProjectData.relations.forEach(rel => {
        if (!blockConceptsMap[rel.block_id]) blockConceptsMap[rel.block_id] = [];
        const conceptObj = currentProjectData.concepts.find(c => c.concept_id === rel.concept_id);
        if (conceptObj) {
            blockConceptsMap[rel.block_id].push(conceptObj.name);
        }
    });

    currentProjectData.blocks.forEach((block, idx) => {
        const card = document.createElement('div');
        card.className = 'storyboard-card glass';

        // Buscar si tiene un asset asignado
        const clipAsignado = currentProjectData.clips.find(c => c.block_id === block.block_id && c.track_lane === 1);
        let assetDetails = 'Buscando video...';
        if (clipAsignado) {
            if (clipAsignado.asset_id.startsWith('PLACEHOLDER')) {
                assetDetails = '<span style="color: var(--color-warning);"><i class="fa-solid fa-triangle-exclamation"></i> Placeholder temporal</span>';
            } else {
                assetDetails = `<span style="color: var(--color-success);"><i class="fa-solid fa-video"></i> Asset: ${clipAsignado.asset_id}</span>`;
            }
        }

        const conceptsList = blockConceptsMap[block.block_id] || [];
        const conceptsHTML = conceptsList.map(c => `<span class="concept-tag">${c}</span>`).join('');

        card.innerHTML = `
            <div class="storyboard-card-header">
                <span class="scene-num">Bloque #${idx + 1}</span>
                <span class="badge badge-outline">${block.intent}</span>
            </div>
            <div class="storyboard-card-body">
                <p class="block-text">"${block.text_original}"</p>
                <div class="concept-tags">
                    ${conceptsHTML || '<span class="concept-tag" style="opacity:0.5;">Sin conceptos</span>'}
                </div>
            </div>
            <div class="storyboard-card-footer">
                <span><i class="fa-solid fa-clock"></i> Duración: ${block.duration_seconds.toFixed(2)}s</span>
                <span>${assetDetails}</span>
            </div>
        `;
        grid.appendChild(card);
    });
}

// RENDERIZADO DEL DIARIO DE EVENTOS
function renderJournalTable() {
    const tbody = document.getElementById('journal-tbody');
    if (!currentProjectData || currentProjectData.journal.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="3" style="text-align: center; color: var(--text-muted);">
                    El diario está vacío. Inicializa la ejecución del proyecto.
                </td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = '';
    currentProjectData.journal.forEach(event => {
        const tr = document.createElement('tr');
        
        // Hora local legible
        const timeStr = new Date(event.timestamp).toLocaleTimeString();
        
        // Payload formateado de manera compacta
        let payloadCompact = JSON.stringify(event.payload);
        if (payloadCompact.length > 80) {
            payloadCompact = payloadCompact.slice(0, 80) + '...';
        }

        tr.innerHTML = `
            <td class="event-time">${timeStr}</td>
            <td><span class="badge ${getEventBadgeClass(event.event_type)}">${event.event_type}</span></td>
            <td class="event-payload" title='${JSON.stringify(event.payload, null, 2)}'>${payloadCompact}</td>
        `;
        tbody.appendChild(tr);
    });
}

function getEventBadgeClass(eventType) {
    if (eventType.includes('Failed') || eventType.includes('Error')) return 'badge-danger';
    if (eventType.includes('Completed') || eventType.includes('Created')) return 'badge-success';
    if (eventType.includes('Started')) return 'badge-warning';
    return 'badge-outline';
}

// =============================================================================
// EXPORTACIÓN Y DESCARGAS
// =============================================================================
function handleDownloadExport() {
    if (!currentProjectId) return;
    window.open(`/api/projects/${currentProjectId}/download-export`, '_blank');
}

/**
 * Dispara una re-exportación rápida del XML usando la configuración actual
 * del proyecto (NLE y OS), sin ejecutar el pipeline completo.
 */
async function handleReExport() {
    if (!currentProjectId) return;

    const btn = document.getElementById('btn-re-export');

    // Leer opciones de exportación del panel de control lateral si existen,
    // o usar valores predeterminados sensatos.
    const exportFormat = document.getElementById('run-export')?.value ?? 'davinci';
    const targetOs     = document.getElementById('run-target-os')?.value ?? 'windows';
    const noCaptions   = document.getElementById('run-no-captions')?.checked ?? false;
    const omitSpatial  = document.getElementById('run-omit-spatial')?.checked ?? false;

    // Estado de carga
    const originalHTML = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> Generando XML…`;

    try {
        const res = await fetch(`/api/projects/${currentProjectId}/re-export`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                export: exportFormat,
                target_os: targetOs,
                no_captions: noCaptions,
                omit_spatial: omitSpatial,
            })
        });

        const data = await res.json();

        if (!res.ok) {
            showToast(`❌ Error al exportar: ${data.detail || 'Error desconocido'}`, 'error', 5000);
            return;
        }

        // Éxito: mostrar toast, activar botón de descarga con animación de pulso
        const warnings = data.warnings?.length > 0
            ? ` (${data.warnings.length} advertencia${data.warnings.length > 1 ? 's' : ''})`
            : '';
        showToast(`✅ XML generado correctamente — ${data.clip_count} clip(s)${warnings}`, 'success', 4000);

        const downloadBtn = document.getElementById('btn-download-xml');
        downloadBtn.classList.remove('hidden');
        downloadBtn.classList.add('pulse-once');
        setTimeout(() => downloadBtn.classList.remove('pulse-once'), 1400);

        // Refrescar datos para que el journal refleje el nuevo ExportationCompleted
        await refreshProjectDetails();

    } catch (err) {
        showToast(`❌ Error de conexión al re-exportar: ${err.message}`, 'error', 5000);
    } finally {
        btn.disabled = false;
        btn.innerHTML = originalHTML;
    }
}

// =============================================================================
// MINIATURAS DE CLIPS
// =============================================================================

/** Caché en memoria: assetId → URL del objeto blob o 'none' */
const thumbnailCache = {};

/**
 * Carga de forma asíncrona la miniatura de un asset y la aplica como
 * background-image del elemento del clip en la línea de tiempo.
 * Si el backend devuelve 204 (sin miniatura) no modifica el elemento.
 * @param {HTMLElement} el  - elemento del clip (.timeline-clip-item)
 * @param {string} assetId - ID del asset del que se extrae la miniatura
 */
async function loadClipThumbnail(el, assetId) {
    if (!currentProjectId) return;

    // Usar caché si ya fue cargada en esta sesión
    if (thumbnailCache[assetId]) {
        if (thumbnailCache[assetId] !== 'none') {
            applyThumbnailToClip(el, thumbnailCache[assetId]);
        }
        return;
    }

    try {
        const res = await fetch(
            `/api/projects/${currentProjectId}/assets/${encodeURIComponent(assetId)}/thumbnail`
        );
        if (res.status === 204 || !res.ok) {
            thumbnailCache[assetId] = 'none';
            return;
        }
        const blob = await res.blob();
        const url  = URL.createObjectURL(blob);
        thumbnailCache[assetId] = url;
        applyThumbnailToClip(el, url);
    } catch {
        thumbnailCache[assetId] = 'none';
    }
}

/**
 * Aplica una URL de imagen como fondo semitransparente del bloque del clip.
 * @param {HTMLElement} el  - elemento del clip
 * @param {string} url      - URL object (blob:) de la miniatura JPEG
 */
function applyThumbnailToClip(el, url) {
    el.style.backgroundImage = `linear-gradient(
        to bottom,
        rgba(10, 10, 20, 0.55) 0%,
        rgba(10, 10, 20, 0.35) 40%,
        rgba(10, 10, 20, 0.65) 100%
    ), url('${url}')`;
    el.style.backgroundSize   = 'auto 100%, cover';
    el.style.backgroundPosition = 'center, center';
    el.style.backgroundRepeat   = 'no-repeat, no-repeat';
    el.classList.add('has-thumbnail');
}

// =============================================================================
// PANEL DE REENCUADRE INTERACTIVO (Opción 1 — Manual)
// =============================================================================

// Estado local del editor de reencuadre
const reframeState = {
    clipId: null,
    projectId: null,
    xInterest: 0.5
};

// Geometría del simulador
//   Viewport 9:16 → 120 × 213 px
//   Fuente  16:9  → 378 × 213 px  (213 * 16/9 ≈ 378)
//   Máximo desplazamiento horizontal = 378 - 120 = 258 px
const SIM_VIEWPORT_W = 120;
const SIM_SOURCE_W   = 378;
const SIM_MAX_OFFSET = SIM_SOURCE_W - SIM_VIEWPORT_W;  // 258 px

/**
 * Abre el panel de reencuadre y carga los datos del clip seleccionado.
 * @param {Object} clip - objeto clip del timeline (track_lane === 1)
 */
function openReframePanel(clip) {
    // Resaltar clip seleccionado
    document.querySelectorAll('#lane-v1 .timeline-clip-item').forEach(el => {
        el.classList.remove('selected');
    });
    // Encontrar el elemento clicado
    const laneEl = document.getElementById('lane-v1');
    const clipEls = laneEl.querySelectorAll('.timeline-clip-item');
    // Match por posición (el evento burbujea desde el que fue clickeado)
    // — la selección visual se hace en el listener de arriba; aquí usamos clip_id para identificar
    reframeState.clipId    = clip.clip_id;
    reframeState.projectId = currentProjectId;

    // Calcular x_interest actual desde position_offset_x almacenado
    // Fórmula inversa: x_interest = 0.5 - position_offset_x
    const storedOffset = clip.position_offset_x ?? 0;
    const xInterest = Math.min(1, Math.max(0, parseFloat((0.5 - storedOffset).toFixed(3))));
    reframeState.xInterest = xInterest;

    // Actualizar UI con datos del clip
    document.getElementById('reframe-clip-id-badge').textContent = clip.clip_id.slice(-8);
    document.getElementById('reframe-time-range').textContent =
        `${clip.timeline_start.toFixed(1)}s – ${clip.timeline_end.toFixed(1)}s`;

    // Inicializar slider al valor actual
    const slider = document.getElementById('reframe-x-slider');
    slider.value = xInterest;
    updateReframeUI(xInterest);

    // Cargar miniatura en el simulador 9:16 si está disponible
    const simSource = document.getElementById('reframe-preview-source-16-9');
    const cachedThumb = thumbnailCache[clip.asset_id];
    if (cachedThumb && cachedThumb !== 'none') {
        simSource.style.backgroundImage = `url('${cachedThumb}')`;
        simSource.style.backgroundSize = 'cover';
        simSource.style.backgroundPosition = 'center';
        simSource.dataset.hasThumb = 'true';
    } else if (!clip.asset_id.startsWith('PLACEHOLDER:')) {
        // Pedir la miniatura en background y actualizar cuando llegue
        fetch(`/api/projects/${currentProjectId}/assets/${encodeURIComponent(clip.asset_id)}/thumbnail`)
            .then(r => (r.status === 204 || !r.ok) ? null : r.blob())
            .then(blob => {
                if (!blob) return;
                const url = URL.createObjectURL(blob);
                thumbnailCache[clip.asset_id] = url;
                // Si el panel sigue abierto con el mismo clip, actualizar visualmente
                if (reframeState.clipId === clip.clip_id) {
                    simSource.style.backgroundImage = `url('${url}')`;
                    simSource.style.backgroundSize = 'cover';
                    simSource.style.backgroundPosition = 'center';
                    // También actualizar el clip en el timeline
                    const clipEl = document.querySelector(
                        `#lane-v1 .timeline-clip-item[data-clip-id="${clip.clip_id}"]`
                    );
                    if (clipEl) applyThumbnailToClip(clipEl, url);
                }
            })
            .catch(() => {});
    } else {
        // Placeholder: limpiar miniatura del simulador (dejar el gradiente)
        simSource.style.backgroundImage = '';
        delete simSource.dataset.hasThumb;
    }

    // Mostrar panel
    const panel = document.getElementById('reframe-editor-panel');
    panel.classList.remove('hidden');

    // Ocultar estado de guardado anterior
    const status = document.getElementById('reframe-save-status');
    status.className = 'reframe-save-status hidden';
    status.textContent = '';
}

/**
 * Actualiza todos los elementos reactivos del panel según el valor de x_interest.
 * @param {number} xVal - valor entre 0.0 (izq.) y 1.0 (der.)
 */
function updateReframeUI(xVal) {
    reframeState.xInterest = xVal;

    // Etiqueta de valor
    const label = document.getElementById('reframe-value-label');
    if (Math.abs(xVal - 0.5) < 0.005) {
        label.textContent = `Centro (0.50)`;
    } else if (xVal < 0.5) {
        label.textContent = `Izq. (${xVal.toFixed(2)})`;
    } else {
        label.textContent = `Der. (${xVal.toFixed(2)})`;
    }

    // Offset calculado (read-only)
    const offset = parseFloat(-(xVal - 0.5).toFixed(3));
    document.getElementById('reframe-computed-offset').textContent = offset.toFixed(3);

    // Animación del simulador 9:16
    // left del source = -(x_interest * max_offset)
    // Cuando x=0 (extremo izq): left=0  → vemos la zona izquierda del source
    // Cuando x=1 (extremo der): left=-258 → vemos la zona derecha del source
    const sourceLeft = -(xVal * SIM_MAX_OFFSET);
    document.getElementById('reframe-preview-source-16-9').style.left = `${sourceLeft}px`;

    // Mover el indicador de sujeto dentro del source (siempre en centro de la ventana)
    // El indicador se queda en el centro de la ventana visible, que dentro del source está en:
    // posición = viewport_center_dentro_source = (SIM_VIEWPORT_W/2) - sourceLeft (relativo al source)
    const subjectLeftInSource = (SIM_VIEWPORT_W / 2) - sourceLeft;
    document.getElementById('reframe-subject-indicator').style.left =
        `${subjectLeftInSource}px`;

    // Actualizar clase active de botones preset
    document.querySelectorAll('.preset-btn').forEach(btn => {
        const btnVal = parseFloat(btn.dataset.value);
        btn.classList.toggle('active', Math.abs(xVal - btnVal) < 0.005);
    });
}

/**
 * Cierra el panel de reencuadre y desselecciona clips.
 */
function closeReframePanel() {
    document.getElementById('reframe-editor-panel').classList.add('hidden');
    document.querySelectorAll('#lane-v1 .timeline-clip-item').forEach(el => {
        el.classList.remove('selected');
    });
    reframeState.clipId = null;
}

/**
 * Envía la actualización de reencuadre al backend.
 */
async function saveReframe() {
    if (!reframeState.clipId || !reframeState.projectId) return;

    const btn = document.getElementById('btn-save-reframe');
    const status = document.getElementById('reframe-save-status');

    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Guardando...';
    status.className = 'reframe-save-status hidden';

    try {
        const res = await fetch(
            `/api/projects/${reframeState.projectId}/clips/${reframeState.clipId}/reframe`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ x_interest: reframeState.xInterest })
            }
        );

        if (!res.ok) {
            const data = await res.json();
            throw new Error(data.detail || 'Error desconocido del servidor.');
        }

        const result = await res.json();
        status.textContent = `✓ Reencuadre guardado. Offset: ${result.position_offset_x}`;
        status.className = 'reframe-save-status success';

        // Refrescar datos del proyecto para que el tooltip del clip muestre el nuevo valor
        await refreshProjectDetails();

    } catch (err) {
        status.textContent = `✗ ${err.message}`;
        status.className = 'reframe-save-status error';
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="fa-solid fa-floppy-disk"></i> Guardar Reencuadre';
    }
}

// --- Registro de eventos del panel de reencuadre ---
document.addEventListener('DOMContentLoaded', () => {
    // Slider de posición horizontal
    document.getElementById('reframe-x-slider').addEventListener('input', (e) => {
        updateReframeUI(parseFloat(e.target.value));
    });

    // Botones de posición rápida (presets)
    document.querySelectorAll('.preset-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            const val = parseFloat(btn.dataset.value);
            document.getElementById('reframe-x-slider').value = val;
            updateReframeUI(val);
        });
    });

    // Botón de cerrar panel
    document.getElementById('btn-close-reframe').addEventListener('click', closeReframePanel);

    // Botón de guardar
    document.getElementById('btn-save-reframe').addEventListener('click', saveReframe);
});

// =============================================================================
// MODAL DE CONFIGURACIÓN DE PROVEEDORES DE IA (VB-ENG-003)
// =============================================================================

let settingsCatalog = null;  // caché del catálogo de proveedores

async function openSettingsModal() {
    document.getElementById('settings-modal').classList.remove('hidden');
    await loadSettingsIntoModal();
}

function closeSettingsModal() {
    document.getElementById('settings-modal').classList.add('hidden');
}

/**
 * Carga la configuración actual + catálogo y renderiza las tarjetas de
 * proveedores agrupadas por categoría (llm / image).
 */
async function loadSettingsIntoModal() {
    const llmList = document.getElementById('llm-providers-list');
    const imageList = document.getElementById('image-providers-list');
    llmList.innerHTML = '<div class="empty-state" style="padding:10px;font-size:0.85rem;"><i class="fa-solid fa-circle-notch fa-spin"></i> Cargando...</div>';
    imageList.innerHTML = '';

    try {
        const [configRes, catalogRes] = await Promise.all([
            fetch('/api/settings/providers'),
            fetch('/api/settings/models')
        ]);
        const config = await configRes.json();
        settingsCatalog = await catalogRes.json();
        const providers = config.providers || {};
        const activeLlm = config.active_llm;
        const activeImage = config.active_image;

        // Renderizar por categoría
        llmList.innerHTML = '';
        imageList.innerHTML = '';

        Object.entries(settingsCatalog).forEach(([pid, meta]) => {
            const pConfig = providers[pid] || { has_key: false, api_key_masked: '', model: meta.default_model, enabled: false };
            const card = buildProviderCard(pid, meta, pConfig, activeLlm, activeImage);
            if (meta.category === 'llm') {
                llmList.appendChild(card);
            } else {
                imageList.appendChild(card);
            }
        });

        // Si no hay proveedores con key, mostrar nota
        if (llmList.children.length === 0) llmList.innerHTML = '<p class="empty-state" style="padding:10px;">No hay proveedores LLM disponibles.</p>';
        if (imageList.children.length === 0) imageList.innerHTML = '<p class="empty-state" style="padding:10px;">No hay proveedores de imagen disponibles.</p>';

    } catch (err) {
        llmList.innerHTML = `<div class="empty-state" style="color:var(--color-danger);"><i class="fa-solid fa-triangle-exclamation"></i> Error al cargar: ${err.message}</div>`;
        imageList.innerHTML = '';
    }
}

/**
 * Construye una tarjeta de proveedor con radio (activar), input de key,
 * select de modelo y botón de test.
 */
function buildProviderCard(pid, meta, pConfig, activeLlm, activeImage) {
    const isActive = (meta.category === 'llm' && pid === activeLlm) ||
                     (meta.category === 'image' && pid === activeImage);
    const hasKey = pConfig.has_key;
    const radioName = meta.category === 'llm' ? 'active_llm' : 'active_image';

    const card = document.createElement('div');
    card.className = 'provider-card';
    if (isActive) card.classList.add('active-provider');
    if (hasKey) card.classList.add('has-key');
    card.dataset.pid = pid;
    card.dataset.category = meta.category;

    const statusBadge = hasKey
        ? `<span class="key-status-badge configured" data-status><i class="fa-solid fa-check"></i> ${pConfig.api_key_masked || 'Configurada'}</span>`
        : `<span class="key-status-badge empty" data-status>Sin configurar</span>`;

    // Opciones de modelo
    const modelOptions = (meta.models || [meta.default_model]).map(m =>
        `<option value="${m}" ${m === pConfig.model ? 'selected' : ''}>${m}</option>`
    ).join('');

    card.innerHTML = `
        <div class="provider-card-header">
            <label class="provider-card-label">
                <input type="radio" name="${radioName}" value="${pid}" ${isActive ? 'checked' : ''} ${!hasKey ? 'disabled' : ''}>
                <span>
                    ${meta.label}
                    <div class="provider-card-desc">${meta.description || ''}</div>
                </span>
            </label>
            ${statusBadge}
        </div>
        <div class="provider-card-body">
            <input type="password" placeholder="${hasKey ? '•••••••• (dejar vacío para mantener)' : 'Pega tu API key aquí'}"
                   data-key-input autocomplete="off">
            <select data-model-select>${modelOptions}</select>
            <button type="button" class="btn-test-provider" data-test-btn>
                <i class="fa-solid fa-vial"></i> Probar
            </button>
        </div>
        <div class="provider-card-footer" data-footer></div>
    `;

    // Listener del botón Probar
    card.querySelector('[data-test-btn]').addEventListener('click', (e) => handleTestProvider(e, pid, card));
    // Listener del input de key: al pegar/escribir una key, habilitar el radio y
    // AUTO-SELECCIONARLO como proveedor activo de su categoría. Así es imposible
    // dejar una key configurada sin activar por error.
    const keyInput = card.querySelector('[data-key-input]');
    const radio = card.querySelector(`input[name="${radioName}"]`);
    keyInput.addEventListener('input', () => {
        if (keyInput.value.trim()) {
            radio.disabled = false;
            radio.checked = true;
            // Actualizar highlight visual de la tarjeta activa
            document.querySelectorAll(`.provider-card[data-category="${card.dataset.category}"]`)
                .forEach(c => c.classList.remove('active-provider'));
            card.classList.add('active-provider');
        }
    });

    return card;
}

/**
 * Valida una API key contra el proveedor.
 */
async function handleTestProvider(e, pid, card) {
    const btn = e.currentTarget;
    const keyInput = card.querySelector('[data-key-input]');
    const badge = card.querySelector('[data-status]');
    const footer = card.querySelector('[data-footer]');
    const apiKey = keyInput.value.trim();

    if (!apiKey && !badge.classList.contains('configured')) {
        showToast('Introduce una API key primero.', 'warning');
        return;
    }

    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Probando...';
    badge.className = 'key-status-badge testing';
    badge.textContent = 'Probando...';
    footer.innerHTML = '';

    try {
        const body = apiKey ? { api_key: apiKey } : {};
        const res = await fetch(`/api/settings/providers/${pid}/test`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        const data = await res.json();

        if (data.valid) {
            badge.className = 'key-status-badge valid';
            badge.innerHTML = '<i class="fa-solid fa-circle-check"></i> Válida';
            footer.innerHTML = '<span style="color:var(--color-success);">✓ La API key funciona correctamente.</span>';
            // Habilitar Y auto-seleccionar el radio de activación (como al pegar key)
            const radio = card.querySelector('input[type="radio"]');
            radio.disabled = false;
            radio.checked = true;
            document.querySelectorAll(`.provider-card[data-category="${card.dataset.category}"]`)
                .forEach(c => c.classList.remove('active-provider'));
            card.classList.add('active-provider', 'has-key');
        } else {
            badge.className = 'key-status-badge invalid';
            badge.innerHTML = '<i class="fa-solid fa-circle-xmark"></i> Inválida';
            footer.innerHTML = `<span class="key-error">✗ ${data.error || 'Key inválida.'}</span>`;
        }
    } catch (err) {
        badge.className = 'key-status-badge invalid';
        badge.innerHTML = '<i class="fa-solid fa-circle-xmark"></i> Error';
        footer.innerHTML = `<span class="key-error">✗ Error de conexión: ${err.message}</span>`;
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="fa-solid fa-vial"></i> Probar';
    }
}

/**
 * Guarda toda la configuración del modal.
 */
async function handleSaveSettings(e) {
    e.preventDefault();

    const saveBtn = e.submitter || document.querySelector('#settings-form button[type="submit"]');
    const originalHTML = saveBtn.innerHTML;
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Guardando...';

    // Recopilar datos de todas las tarjetas
    const providers = {};
    document.querySelectorAll('.provider-card').forEach(card => {
        const pid = card.dataset.pid;
        const keyInput = card.querySelector('[data-key-input]');
        const modelSelect = card.querySelector('[data-model-select]');
        const radio = card.querySelector('input[type="radio"]');
        providers[pid] = {
            api_key: keyInput.value.trim(),
            model: modelSelect.value,
            enabled: !radio.disabled && radio.checked
        };
    });

    // Proveedor activo por categoría
    const activeLlmRadio = document.querySelector('input[name="active_llm"]:checked');
    const activeImageRadio = document.querySelector('input[name="active_image"]:checked');
    const payload = {
        active_llm: activeLlmRadio ? activeLlmRadio.value : null,
        active_image: activeImageRadio ? activeImageRadio.value : null,
        providers: providers
    };

    try {
        const res = await fetch('/api/settings/providers', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Error desconocido');

        showToast('✓ Configuración guardada correctamente.', 'success');
        closeSettingsModal();
    } catch (err) {
        showToast(`✗ Error al guardar: ${err.message}`, 'error', 5000);
    } finally {
        saveBtn.disabled = false;
        saveBtn.innerHTML = originalHTML;
    }
}
