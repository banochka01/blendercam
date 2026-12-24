# SPDX-License-Identifier: GPL-3.0-or-later
import secrets
from urllib.parse import quote

import bpy
import bpy.utils.previews
from bpy.app.handlers import persistent
from bpy.props import (BoolProperty, BoolVectorProperty, EnumProperty, FloatProperty,
                       IntProperty, PointerProperty, StringProperty)

from . import engine, qr, takes, video

_previews = None


def new_code():
    return f"{secrets.randbelow(10 ** 6):06d}"


def make_qr(addresses, port, code):
    _previews.clear()
    if not addresses:
        return
    try:
        matrix = qr.encode(f"blendercam://c?h={','.join(addresses[:3])}&p={port}&k={quote(code)}")
    except ValueError:  # an unusually long code
        return
    quiet, zoom = 4, 8
    size = (len(matrix) + 2 * quiet) * zoom
    pixels = []
    for y in reversed(range(size)):  # previews start at the bottom row
        row = y // zoom - quiet
        for x in range(size):
            col = x // zoom - quiet
            dark = 0 <= row < len(matrix) and 0 <= col < len(matrix) and matrix[row][col]
            pixels += (0.0, 0.0, 0.0, 1.0) if dark else (1.0, 1.0, 1.0, 1.0)
    image = _previews.new("qr")
    image.image_size = size, size
    image.image_pixels_float = pixels


class BlenderCamPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    port: IntProperty(name="Порт", default=8765, min=1024, max=65535)
    code: StringProperty(name="Код", description="Код подключения, который вводится на телефоне")

    def draw(self, context):
        self.layout.prop(self, "port")
        self.layout.prop(self, "code")


class BlenderCamSettings(bpy.types.PropertyGroup):
    camera: PointerProperty(
        name="Камера", type=bpy.types.Object, poll=lambda self, obj: obj.type == 'CAMERA',
        description="Если пусто, используется активная камера сцены")
    scale: FloatProperty(
        name="Ход камеры", default=1.0, min=0.01, max=1000.0, soft_min=0.1, soft_max=100.0,
        description="Сколько единиц Blender проходит камера на метр движения телефона")
    smooth: FloatProperty(
        name="Сглаживание", default=0.3, min=0.0, max=1.0, subtype='FACTOR',
        description="Плавность во время съёмки. В готовом дубле её можно изменить")
    fly_speed: FloatProperty(
        name="Скорость полёта", default=2.0, min=0.01, max=1000.0, soft_max=50.0,
        description="Скорость при полном отклонении джойстика, единиц Blender в секунду")
    torch: BoolProperty(
        name="Фонарик", description="Свет рядом с объективом, как у телефона. Идёт за рукой, а не за сглаженной камерой")
    torch_power: FloatProperty(
        name="Яркость фонарика", default=200.0, min=0.0, max=10000.0, soft_min=1.0, soft_max=2000.0, unit='POWER')
    record_sound: BoolProperty(
        name="Звук при записи", default=True,
        description="Проигрывать звук сцены во время записи дубля")
    lock_pos: BoolVectorProperty(name="Блокировать", size=3, subtype='XYZ')
    lock_pan: BoolProperty(name="Поворот")
    lock_tilt: BoolProperty(name="Наклон")
    level: BoolProperty(name="Держать горизонт")
    stream: BoolProperty(name="Картинка на телефон", default=True)
    stream_size: EnumProperty(name="Размер", default='960', items=[
        ('640', "640", ""), ('960', "960", ""), ('1280', "1280", ""), ('1920', "1920", "")])
    stream_fps: IntProperty(name="Кадров в секунду", default=30, min=5, max=60)
    stream_quality: IntProperty(name="Качество", default=75, min=30, max=95)
    stream_shading: EnumProperty(
        name="Вид", default='VIEW', items=[
            ('VIEW', "Как в 3D-виде", "То же, что в окне Blender"),
            ('SOLID', "Сплошной", "Быстрее всего"),
            ('MATERIAL', "Материалы", ""),
            ('RENDERED', "Рендер", "Со светом сцены. Само окно Blender можно оставить в лёгком режиме, так быстрее")])
    stream_samples: IntProperty(
        name="Сэмплы EEVEE", default=1, min=1, max=16,
        description="Больше: меньше шума, но реже кадры. Рендер и 3D-вид это не меняет")
    hide_overlays: BoolProperty(name="Скрывать оверлеи", default=True)
    extend_range: BoolProperty(
        name="Продлевать диапазон", default=True,
        description="Увеличивать конечный кадр сцены, если дубль длиннее")


class BLENDERCAM_OT_toggle(bpy.types.Operator):
    bl_idname = "blendercam.toggle"
    bl_label = "Включить BlenderCam"
    bl_description = "Начать или прекратить ждать телефон"

    def execute(self, context):
        if engine.engine:
            engine.stop()
            return {'FINISHED'}
        prefs = context.preferences.addons[__package__].preferences
        if not prefs.code:
            prefs.code = new_code()
            context.preferences.is_dirty = True
        try:
            engine.start(prefs.port, prefs.code)
        except OSError as e:
            self.report({'ERROR'}, f"Порт {prefs.port} не открылся: {e}")
            return {'CANCELLED'}
        make_qr(engine.engine.addresses, prefs.port, prefs.code)
        return {'FINISHED'}


class BLENDERCAM_OT_home(bpy.types.Operator):
    bl_idname = "blendercam.home"
    bl_label = "Вернуть камеру в начало"
    bl_description = "Поставить камеру туда, где она была до подключения телефона"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        e = engine.engine
        return e is not None and e.home is not None and e.take is None

    def execute(self, context):
        camera = context.scene.blendercam.camera or context.scene.camera
        if not camera:
            return {'CANCELLED'}
        engine.engine.go_home(camera)
        return {'FINISHED'}


class BLENDERCAM_PT_main(bpy.types.Panel):
    bl_label = "BlenderCam"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "BlenderCam"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        settings = context.scene.blendercam
        prefs = context.preferences.addons[__package__].preferences
        live = engine.engine

        row = layout.row()
        row.scale_y = 1.4
        row.operator("blendercam.toggle", text="Выключить" if live else "Включить",
                     icon='PAUSE' if live else 'PLAY', depress=live is not None)
        if live:
            box = layout.box().column(align=True)
            if live.phone:
                box.label(text=f"Подключён: {live.phone}", icon='CHECKMARK')
                if live.take:
                    box.label(text="Идёт запись", icon='REC')
                elif live.hold:
                    box.label(text="Пауза: камера не следует за телефоном", icon='PAUSE')
            else:
                if "qr" in _previews:
                    box.label(text="Наведи телефон на код:")
                    box.template_icon(_previews["qr"].icon_id, scale=11)
                    box.label(text="Или введи вручную:")
                for address in live.addresses or ["IP не найден"]:
                    box.label(text=f"Адрес: {address}")
                box.label(text=f"Порт: {live.server.port}")
                box.label(text=f"Код: {prefs.code}")
            if live.error:
                box.label(text=live.error, icon='ERROR')
        else:
            layout.prop(prefs, "port")

        layout.prop(settings, "camera")
        if not (settings.camera or context.scene.camera):
            layout.label(text="В сцене нет камеры", icon='ERROR')
        elif (settings.camera or context.scene.camera).data.type == 'ORTHO':
            layout.label(text="Камера без перспективы: шаг вперёд не виден", icon='ERROR')
        layout.operator("blendercam.home", icon='LOOP_BACK')

        col = layout.column()
        col.prop(settings, "scale")
        col.prop(settings, "smooth")
        col.prop(settings, "fly_speed")
        col.row(align=True).prop(settings, "lock_pos", toggle=True)
        col = layout.column(heading="Блокировать")
        col.prop(settings, "lock_pan")
        col.prop(settings, "lock_tilt")
        col.prop(settings, "level")
        col = layout.column(heading="Свет")
        col.prop(settings, "torch")
        sub = col.column()
        sub.active = settings.torch
        sub.prop(settings, "torch_power", text="Яркость")
        col = layout.column(heading="Запись")
        col.prop(settings, "record_sound")
        col.prop(settings, "extend_range")
        action = takes.active(settings.camera or context.scene.camera)
        if action:
            box = layout.box()
            box.label(text=action.name, icon='ACTION')
            box.prop(action, "blendercam_smooth", slider=True)


class BLENDERCAM_PT_stream(bpy.types.Panel):
    bl_label = "Картинка на телефон"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "BlenderCam"
    bl_parent_id = "BLENDERCAM_PT_main"
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.prop(context.scene.blendercam, "stream", text="")

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        settings = context.scene.blendercam
        layout.active = settings.stream
        for name in ("stream_shading", "stream_size", "stream_fps", "stream_quality", "stream_samples", "hide_overlays"):
            layout.prop(settings, name)
        layout.label(text="Кодек: H.264" if video.available else "Кодек: JPEG", icon='INFO')


@persistent
def _on_load(*_args):
    engine.on_load()


classes = (BlenderCamPreferences, BlenderCamSettings, BLENDERCAM_OT_toggle, BLENDERCAM_OT_home,
           BLENDERCAM_PT_main, BLENDERCAM_PT_stream)


def register():
    global _previews
    _previews = bpy.utils.previews.new()
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Action.blendercam_smooth = FloatProperty(
        name="Сглаживание дубля", min=0.0, max=1.0, subtype='FACTOR', update=takes.on_smooth_changed,
        description="Пересчитывается из исходного движения, без отставания")
    bpy.types.Scene.blendercam = PointerProperty(type=BlenderCamSettings)
    bpy.app.handlers.load_post.append(_on_load)


def unregister():
    engine.stop()
    bpy.app.handlers.load_post.remove(_on_load)
    del bpy.types.Scene.blendercam
    del bpy.types.Action.blendercam_smooth
    bpy.utils.previews.remove(_previews)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
