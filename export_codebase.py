import os
from pathlib import Path

# Các thư mục và file CẦN BỎ QUA (không đưa vào để tránh tràn bộ nhớ)
EXCLUDE_DIRS = {
    'venv', '.git', '__pycache__', '.pytest_cache', 
    'ShowUI', 'OllamaModels', 'tests', '.vscode'
}

EXCLUDE_EXTENSIONS = {
    '.png', '.jpg', '.jpeg', '.gif', '.ico', '.wav', '.mp3', 
    '.pyc', '.exe', '.dll', '.bin', '.pth', '.safetensors'
}

EXCLUDE_FILES = {
    'export_codebase.py', 'jarvis.log', 'apps_cache.json', 'jarvis_full_codebase.txt'
}

OUTPUT_FILE = "jarvis_project_summary.txt"

def generate_tree(dir_path: Path, prefix: str = "") -> str:
    """Tạo sơ đồ cây thư mục gọn gàng."""
    tree_str = ""
    contents = [p for p in dir_path.iterdir() if p.name not in EXCLUDE_DIRS and not p.name.startswith('.')]
    contents.sort(key=lambda c: (not c.is_dir(), c.name.lower()))
    
    pointers = ['├── '] * (len(contents) - 1) + ['└── ']
    for pointer, path in zip(pointers, contents):
        tree_str += f"{prefix}{pointer}{path.name}\n"
        if path.is_dir():
            extension = '│   ' if pointer == '├── ' else '    '
            tree_str += generate_tree(path, prefix=prefix + extension)
    return tree_str

def main():
    root_dir = Path(__file__).parent.resolve()
    
    with open(OUTPUT_FILE, "w", encoding="utf-8") as out:
        out.write("==================================================\n")
        out.write("CẤU TRÚC THƯ MỤC DỰ ÁN JARVIS HỆN TẠI\n")
        out.write("==================================================\n\n")
        out.write(f"Jarvis/\n{generate_tree(root_dir)}\n\n")
        
        out.write("==================================================\n")
        out.write("CHI TIẾT NỘI DUNG CÁC FILE MÃ NGUỒN\n")
        out.write("==================================================\n\n")
        
        for root, dirs, files in os.walk(root_dir):
            # Bỏ qua thư mục cấm
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith('.')]
            
            for file in files:
                if file in EXCLUDE_FILES:
                    continue
                    
                file_path = Path(root) / file
                if file_path.suffix.lower() in EXCLUDE_EXTENSIONS:
                    continue
                    
                rel_path = file_path.relative_to(root_dir)
                out.write(f"\n\n{'='*60}\n FILE: {rel_path}\n{'='*60}\n\n")
                
                try:
                    content = file_path.read_text(encoding="utf-8", errors="replace")
                    out.write(content)
                except Exception as e:
                    out.write(f"[Không thể đọc file: {e}]")
                    
    print(f"✅ Đã xuất toàn bộ dữ liệu dự án ra file: {OUTPUT_FILE}")

if __name__ == "__main__":
    main()