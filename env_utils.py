import os
import sys


def _prepend_to_path(path):
    """Agrega un directorio al PATH del proceso evitando duplicados."""
    if not path:
        return
    path = os.path.abspath(path)
    parts = [p for p in os.environ.get('PATH', '').split(os.pathsep) if p]
    normalized = {os.path.normcase(os.path.abspath(p)) for p in parts}
    if os.path.normcase(path) not in normalized:
        os.environ['PATH'] = path + os.pathsep + os.environ.get('PATH', '')


def enable_python_ffmpeg():
    """
    Expone el binario de ffmpeg incluido por imageio-ffmpeg cuando no hay
    una instalacion del sistema visible en PATH.
    """
    try:
        import shutil
        if shutil.which("ffmpeg"):
            return

        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        if ffmpeg_exe and os.path.exists(ffmpeg_exe):
            portable_ffmpeg = _ensure_ffmpeg_command_name(ffmpeg_exe)
            os.environ['IMAGEIO_FFMPEG_EXE'] = portable_ffmpeg
            _prepend_to_path(os.path.dirname(portable_ffmpeg))
    except Exception as e:
        print(f"Advertencia: No se pudo habilitar ffmpeg de Python: {e}", file=sys.stderr)


def _ensure_ffmpeg_command_name(ffmpeg_exe):
    """
    yt-dlp comprueba que exista un comando llamado ffmpeg. imageio-ffmpeg
    distribuye el binario con version en el nombre, asi que creamos una copia
    cacheada con el nombre esperado cuando hace falta.
    """
    expected_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    if os.path.basename(ffmpeg_exe).lower() == expected_name:
        return ffmpeg_exe

    import shutil
    import tempfile

    base_dir = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    target_dir = os.path.join(base_dir, "VisualBrian", "ffmpeg")
    target_path = os.path.join(target_dir, expected_name)
    os.makedirs(target_dir, exist_ok=True)

    needs_copy = (
        not os.path.exists(target_path)
        or os.path.getsize(target_path) != os.path.getsize(ffmpeg_exe)
    )
    if needs_copy:
        shutil.copy2(ffmpeg_exe, target_path)
    return target_path


def get_ffmpeg_exe():
    """Devuelve una ruta ejecutable de ffmpeg, si esta disponible."""
    try:
        import shutil
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            return ffmpeg

        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        if ffmpeg and os.path.exists(ffmpeg):
            return ffmpeg
    except Exception:
        return None
    return None


def get_yt_dlp_runtime_options():
    """Opciones compartidas para que yt-dlp encuentre runtimes locales."""
    options = {}

    ffmpeg = get_ffmpeg_exe()
    if ffmpeg:
        options['ffmpeg_location'] = ffmpeg

    try:
        import shutil
        node = shutil.which("node")
        if node:
            options['js_runtimes'] = {'node': {'path': node}}
    except Exception:
        pass

    return options


def refresh_system_path():
    """
    Refresca la variable de entorno PATH del proceso actual
    usando los valores más recientes del registro del sistema (Machine + User).
    Esto es necesario en Windows porque las instalaciones con winget no
    actualizan el PATH de los procesos que ya están en ejecución.
    """
    if sys.platform != 'win32':
        return
    
    try:
        import winreg
        
        # Leer Machine PATH
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment') as key:
            machine_path, _ = winreg.QueryValueEx(key, 'Path')
        
        # Leer User PATH
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Environment') as key:
            user_path, _ = winreg.QueryValueEx(key, 'Path')
        
        # Combinar y establecer
        new_path = machine_path + ";" + user_path
        os.environ['PATH'] = new_path
    except Exception as e:
        print(f"Advertencia: No se pudo refrescar PATH desde el registro: {e}", file=sys.stderr)


def setup_environment():
    """Configura el entorno del proceso: codificación UTF-8 y PATH actualizado."""
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')
    
    refresh_system_path()
    enable_python_ffmpeg()


# Ejecutar setup al importar el módulo para que esté listo antes de cualquier uso de yt-dlp
setup_environment()
