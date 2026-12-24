# SPDX-License-Identifier: GPL-3.0-or-later
import secrets

import bpy
from bpy.app.handlers import persistent
from bpy.props import (BoolProperty, BoolVectorProperty, EnumProperty, FloatProperty,
                       IntProperty, PointerProperty, StringProperty)

from . import engine, net


def new_code():
    return f"{secrets.randbelow(10 ** 6):06d}"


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
        name="Масштаб", default=1.0, min=0.01, max=1000.0, soft_min=0.1, soft_max=100.0,
        description="Сколько единиц Blender проходит камера на метр движения телефона")
    smooth: FloatProperty(name="Сглаживание", default=0.3, min=0.0, max=1.0, subtype='FACTOR')
    lock_pos: BoolVectorProperty(name="Блокировать", size=3, subtype='XYZ')
    lock_pan: BoolProperty(name="Поворот")
    lock_tilt: BoolProperty(name="Наклон")
    level: BoolProperty(name="Держать горизонт")
    stream: BoolProperty(name="Картинка на телефон", default=True)
    stream_size: EnumProperty(name="Размер", default='960', items=[
        ('640', "640", ""), ('960', "960", ""), ('1280', "1280", "")])
    stream_fps: IntProperty(name="Кадров в секунду", default=30, min=5, max=60)
    stream_quality: IntProperty(name="Качество JPEG", default=75, min=30, max=95)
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
                box.label(text="Введи в приложении на телефоне:")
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
        layout.operator("blendercam.home", icon='LOOP_BACK')

        col = layout.column()
        col.prop(settings, "scale")
        col.prop(settings, "smooth")
        col.row(align=True).prop(settings, "lock_pos", toggle=True)
        col = layout.column(heading="Блокировать")
        col.prop(settings, "lock_pan")
        col.prop(settings, "lock_tilt")
        col.prop(settings, "level")
        layout.prop(settings, "extend_range")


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
        for name in ("stream_size", "stream_fps", "stream_quality", "hide_overlays"):
            layout.prop(settings, name)


@persistent
def _on_load(*_args):
    engine.on_load()


classes = (BlenderCamPreferences, BlenderCamSettings, BLENDERCAM_OT_toggle, BLENDERCAM_OT_home,
           BLENDERCAM_PT_main, BLENDERCAM_PT_stream)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.blendercam = PointerProperty(type=BlenderCamSettings)
    bpy.app.handlers.load_post.append(_on_load)


def unregister():
    engine.stop()
    bpy.app.handlers.load_post.remove(_on_load)
    del bpy.types.Scene.blendercam
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
