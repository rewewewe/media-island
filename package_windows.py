"""Make a portable ZIP. Keep the executable path used by existing updaters."""
from pathlib import Path
import zipfile

from installer import APP, MEMBER
from updates import ASSET, VERSION


ROOT = Path(__file__).resolve().parent
GUIDE = f"""Media Island {VERSION} · Windows x64

Распакуйте архив в обычную папку, где можно создавать файлы.
Дважды щёлкните MediaIsland.exe. Устанавливать Python не нужно.
Наведите мышь на плеер, чтобы раскрыть его. Правая кнопка открывает меню.

Под громкостью видно заряд поддерживаемых устройств. Наведите мышь на значок,
чтобы увидеть название. При 20% заряда появится напоминание. Его можно
отключить в меню «Уведомления». Для Logitech G733 нужен запущенный G HUB.

Зажмите Shift при перетаскивании за обложку или фон. Отпустите кнопку мыши
в нужной области, затем отпустите Shift. Выбор положения сохранится.

Рядом с динамиком можно выбрать регулятор. Общая громкость Windows влияет
на все приложения, включая звонки. Для выхода выберите «Выход» в трее.

Для обновления откройте «Проверить обновления» и нажмите «Обновить».
Оставьте имя MediaIsland.exe. При ручном обновлении закройте старый плеер
через «Выход» в трее и замените файл в прежней папке.

Инструкция и исходный код
https://github.com/rewewewe/media-island/tree/v{VERSION}
"""


def package(folder):
    dest = folder / ASSET
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(folder / APP, MEMBER, compress_type=zipfile.ZIP_STORED)
        z.writestr("Media Island/Как запустить.txt", GUIDE.replace("\n", "\r\n").encode("utf-8-sig"))
        for notice in sorted((ROOT / "licenses").glob("*.txt")):
            z.write(notice, "Media Island/licenses/" + notice.name)
    return dest


if __name__ == "__main__":
    print(package(ROOT / "dist"))
