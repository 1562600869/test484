#!/usr/bin/env python3
import http.server
import socketserver
import sqlite3
import json
import os
import urllib.parse
import re

PORT = 8080
DB_FILE = 'subtitles.db'

def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS subtitles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            start_time REAL NOT NULL,
            end_time REAL NOT NULL,
            text TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    ''')
    conn.commit()
    conn.close()

def get_db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

def format_time(seconds):
    total_ms = int(seconds * 1000 + 0.5)
    hours = total_ms // 3600000
    minutes = (total_ms % 3600000) // 60000
    secs = (total_ms % 60000) // 1000
    millis = total_ms % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

def parse_srt_time(time_str):
    parts = re.split(r'[,.]', time_str.strip())
    if len(parts) >= 2:
        time_part = parts[0]
        ms_part = parts[1]
        time_match = re.match(r'(\d+):(\d+):(\d+)', time_part)
        if time_match:
            h, m, s = map(int, time_match.groups())
            ms = int(ms_part.ljust(3, '0')[:3])
            return h * 3600 + m * 60 + s + ms / 1000
    elif len(parts) == 1:
        time_match = re.match(r'(\d+):(\d+):(\d+)', parts[0])
        if time_match:
            h, m, s = map(int, time_match.groups())
            return h * 3600 + m * 60 + s
    return 0.0

def validate_subtitle(start_time, end_time):
    if start_time is None or end_time is None:
        return "start_time 和 end_time 不能为空"
    if start_time < 0:
        return f"start_time 必须 >= 0，当前值: {start_time}"
    if end_time <= start_time:
        return f"end_time 必须 > start_time，当前 start_time: {start_time}, end_time: {end_time}"
    return None

class SubtitleHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory='.', **kwargs)

    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def send_json(self, data, status=200):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def read_body(self):
        content_length = int(self.headers.get('Content-Length', 0))
        return self.rfile.read(content_length).decode('utf-8')

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        
        if parsed.path == '/api/subtitles':
            conn = get_db()
            c = conn.cursor()
            c.execute('SELECT * FROM subtitles ORDER BY start_time ASC')
            rows = c.fetchall()
            subtitles = [dict(row) for row in rows]
            conn.close()
            self.send_json(subtitles)
            return
        
        if parsed.path == '/api/video':
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT value FROM settings WHERE key = 'video_url'")
            row = c.fetchone()
            conn.close()
            self.send_json({'video_url': row['value'] if row else ''})
            return
        
        if parsed.path == '/api/subtitles/export':
            conn = get_db()
            c = conn.cursor()
            c.execute('SELECT * FROM subtitles ORDER BY start_time ASC')
            rows = c.fetchall()
            conn.close()
            
            srt_content = ''
            for i, row in enumerate(rows, 1):
                srt_content += f"{i}\n"
                srt_content += f"{format_time(row['start_time'])} --> {format_time(row['end_time'])}\n"
                srt_content += f"{row['text']}\n\n"
            
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Disposition', 'attachment; filename=subtitles.srt')
            self.end_headers()
            self.wfile.write(srt_content.encode('utf-8'))
            return
        
        if parsed.path == '/' or parsed.path == '/index.html':
            self.path = '/index.html'
            return super().do_GET()
        
        return super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        
        if parsed.path == '/api/subtitles':
            body = json.loads(self.read_body())
            start_time = body.get('start_time')
            end_time = body.get('end_time')
            error = validate_subtitle(start_time, end_time)
            if error:
                self.send_json({'error': error}, 400)
                return
            conn = get_db()
            c = conn.cursor()
            c.execute(
                'INSERT INTO subtitles (start_time, end_time, text) VALUES (?, ?, ?)',
                (start_time, end_time, body.get('text', ''))
            )
            conn.commit()
            subtitle_id = c.lastrowid
            c.execute('SELECT * FROM subtitles WHERE id = ?', (subtitle_id,))
            row = c.fetchone()
            conn.close()
            self.send_json(dict(row), 201)
            return
        
        if parsed.path == '/api/subtitles/import':
            body = json.loads(self.read_body())
            srt_content = body.get('content', '')
            
            pattern = re.compile(
                r'(\d+)\n'
                r'(\d+:\d+:\d+[,.]\d+)\s*-->\s*(\d+:\d+:\d+[,.]\d+)\n'
                r'(.*?)\n\n',
                re.DOTALL
            )
            
            conn = get_db()
            c = conn.cursor()
            c.execute('DELETE FROM subtitles')
            
            for match in pattern.finditer(srt_content):
                start_time = parse_srt_time(match.group(2))
                end_time = parse_srt_time(match.group(3))
                text = match.group(4).strip()
                c.execute(
                    'INSERT INTO subtitles (start_time, end_time, text) VALUES (?, ?, ?)',
                    (start_time, end_time, text)
                )
            
            conn.commit()
            
            c.execute('SELECT * FROM subtitles ORDER BY start_time ASC')
            rows = c.fetchall()
            subtitles = [dict(row) for row in rows]
            conn.close()
            self.send_json(subtitles)
            return
        
        if parsed.path == '/api/video':
            body = json.loads(self.read_body())
            video_url = body.get('video_url', '')
            conn = get_db()
            c = conn.cursor()
            c.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('video_url', ?)",
                (video_url,)
            )
            conn.commit()
            conn.close()
            self.send_json({'success': True})
            return
        
        self.send_json({'error': 'Not found'}, 404)

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        match = re.match(r'/api/subtitles/(\d+)', parsed.path)
        
        if match:
            subtitle_id = int(match.group(1))
            body = json.loads(self.read_body())
            start_time = body.get('start_time')
            end_time = body.get('end_time')
            error = validate_subtitle(start_time, end_time)
            if error:
                self.send_json({'error': error}, 400)
                return
            conn = get_db()
            c = conn.cursor()
            c.execute(
                'UPDATE subtitles SET start_time = ?, end_time = ?, text = ? WHERE id = ?',
                (start_time, end_time, body.get('text', ''), subtitle_id)
            )
            conn.commit()
            c.execute('SELECT * FROM subtitles WHERE id = ?', (subtitle_id,))
            row = c.fetchone()
            conn.close()
            if row:
                self.send_json(dict(row))
            else:
                self.send_json({'error': 'Not found'}, 404)
            return
        
        self.send_json({'error': 'Not found'}, 404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        match = re.match(r'/api/subtitles/(\d+)', parsed.path)
        
        if match:
            subtitle_id = int(match.group(1))
            conn = get_db()
            c = conn.cursor()
            c.execute('DELETE FROM subtitles WHERE id = ?', (subtitle_id,))
            conn.commit()
            conn.close()
            self.send_json({'success': True})
            return
        
        self.send_json({'error': 'Not found'}, 404)

    def log_message(self, format, *args):
        pass

if __name__ == '__main__':
    init_db()
    with socketserver.TCPServer(("localhost", PORT), SubtitleHandler) as httpd:
        print(f"字幕制作工具已启动: http://localhost:{PORT}")
        print(f"按 Ctrl+C 停止服务器")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n服务器已停止")
            httpd.shutdown()
