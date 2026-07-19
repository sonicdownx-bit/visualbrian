import argparse
import os
import sys
import yt_dlp
from yt_dlp.utils import download_range_func

def format_duration(seconds):
    if not seconds:
        return "Unknown"
    mins = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{mins:02d}:{secs:02d}"

def main():
    # Evitar problemas de codificación en consolas de Windows
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')

    parser = argparse.ArgumentParser(description="Buscar y descargar fragmentos de videos de YouTube.")
    parser.add_argument("query", type=str, help="Palabras clave de búsqueda")
    parser.add_argument("--start", type=float, default=None, help="Tiempo de inicio en segundos (ej. 10)")
    parser.add_argument("--end", type=float, default=None, help="Tiempo de fin en segundos (ej. 20)")
    parser.add_argument("--outdir", type=str, default="downloads", help="Carpeta de salida para las descargas")
    
    args = parser.parse_args()

    # 1. Configurar búsqueda
    query = args.query
    search_query = f"ytsearch1:{query}"
    print(f"Buscando en YouTube: '{query}'...")

    search_opts = {
        'noplaylist': True,
        'quiet': True,
        'skip_download': True,
    }

    try:
        with yt_dlp.YoutubeDL(search_opts) as ydl:
            info = ydl.extract_info(search_query, download=False)
            
            if not info or 'entries' not in info or not info['entries']:
                print("No se encontraron resultados para la búsqueda.")
                sys.exit(1)
            
            # Obtener el primer resultado
            video_data = info['entries'][0]
            video_url = video_data['webpage_url']
            video_title = video_data.get('title', 'Video sin título')
            video_duration = video_data.get('duration')
            video_id = video_data.get('id')
            channel = video_data.get('uploader', 'Canal desconocido')

            print("\n" + "="*50)
            print("VIDEO ENCONTRADO:")
            print(f"Título:    {video_title}")
            print(f"Canal:     {channel}")
            print(f"Duración:  {format_duration(video_duration)} ({video_duration} segundos)")
            print(f"ID:        {video_id}")
            print(f"URL:       {video_url}")
            print("="*50 + "\n")

    except Exception as e:
        print(f"Error al realizar la búsqueda: {e}")
        sys.exit(1)

    # Validar rangos de tiempo
    if args.start is not None and args.end is not None:
        if args.start < 0 or args.end < 0:
            print("Error: Los tiempos de inicio y fin deben ser mayores o iguales a 0.")
            sys.exit(1)
        if args.start >= args.end:
            print("Error: El tiempo de inicio debe ser menor que el tiempo de fin.")
            sys.exit(1)
        if video_duration and args.end > video_duration:
            print(f"Advertencia: El tiempo de fin ({args.end}s) excede la duración del video ({video_duration}s). Se ajustará al final del video.")
            args.end = video_duration

    # 2. Configurar descarga
    os.makedirs(args.outdir, exist_ok=True)
    
    # Nombre de archivo de salida
    # Limpiar caracteres inválidos para Windows
    clean_title = "".join(c for c in video_title if c.isalnum() or c in (' ', '-', '_')).strip()
    out_template = os.path.join(args.outdir, f"{clean_title}_%(id)s.%(ext)s")

    download_opts = {
        'format': 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best',
        'outtmpl': out_template,
        'noplaylist': True,
    }

    # Configurar descarga segmentada si se especifican tiempos
    if args.start is not None and args.end is not None:
        print(f"Configurando descarga del segmento: {args.start}s a {args.end}s")
        download_opts['download_ranges'] = download_range_func(None, [(args.start, args.end)])
        download_opts['force_keyframes_at_cuts'] = True

    print(f"Iniciando descarga...")
    try:
        with yt_dlp.YoutubeDL(download_opts) as ydl:
            ydl.download([video_url])
        print(f"\n¡Descarga completada con éxito! Revisa la carpeta '{args.outdir}'.")
    except Exception as e:
        print(f"Error durante la descarga: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
