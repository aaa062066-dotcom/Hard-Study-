
import os
import glob

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODULES_DIR = os.path.join(BASE_DIR, "modules")

if not os.path.isdir(MODULES_DIR):
    raise FileNotFoundError(
        "مجلد modules غير موجود داخل Hard Study"
    )

module_files = sorted(
    glob.glob(os.path.join(MODULES_DIR, "*.py"))
)

if not module_files:
    raise FileNotFoundError(
        "لم يتم العثور على ملفات Python داخل modules"
    )

print("Starting Hard Study...")

for module_path in module_files:
    module_name = os.path.basename(module_path)

    print(f"Loading: {module_name}")

    with open(module_path, "r", encoding="utf-8") as file:
        source_code = file.read()

    exec(
        compile(source_code, module_path, "exec"),
        globals()
    )
