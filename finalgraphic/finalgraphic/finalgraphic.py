import math
import random

import pygame
from pygame.locals import *
from OpenGL.GL import *
from OpenGL.GLU import *
from OpenGL.GL.shaders import compileProgram, compileShader

WIDTH, HEIGHT = 1280, 720
BASE_H, L1, L2, L3 = 1.0, 2.0, 1.6, 0.8
BOX, REACH, HOVER = 0.5, 0.45, 2.1
BELT_Z, BELT_TOP = 2.4, 0.5
PICK_X, SPAWN_X = 0.0, -5.5
PALLET_TOP, STACK = 0.1, 3
BELT_SPEED, QUEUE = 2.8, 3    # ความเร็วสายพาน, จำนวนกล่องที่ต่อคิวบนรางได้
LIGHT = (3.0, 9.0, 4.0)
JOINTS = ("base", "shoulder", "elbow", "wrist")
LIMITS = {"shoulder": (-90, 90), "elbow": (-135, 135), "wrist": (-120, 120)}
CAMERAS = ("ORBIT", "CINEMATIC", "TOP", "HAND")
COLORS = ((0.95, 0.25, 0.3), (0.2, 0.85, 0.45), (0.2, 0.55, 1.0))
PALLETS = tuple(   # (x, z) ของพาเลทแต่ละสี จัดเป็นส่วนโค้งด้วยพิกัดเชิงขั้ว
    (2.6 * math.cos(math.radians(a)), -2.6 * math.sin(math.radians(a))) for a in (30, 90, 150)
)

SHADOW_PASS = False   # ตอนวาดเงา จะไม่เปลี่ยนสี
SHOW_AXES = False
SCAN_X = -2.1                 # ตำแหน่งซุ้มสแกนบนสายพาน
BEACONS = ((-6.4, -5.2), (5.8, -5.2))
LAMP = (1.5, 3.55)            # เสาไฟสัญญาณ
SCENERY = {}                  # display list ของอุปกรณ์ที่ไม่ขยับ


# ============================ คณิตศาสตร์ ============================
def forward_kinematics(a):
    """มุมข้อต่อ -> ตำแหน่ง ศอก, ข้อมือ, ปลายมือ"""
    yaw = math.radians(a["base"])
    total, r, y, points = 0.0, 0.0, BASE_H, []
    for name, length in (("shoulder", L1), ("elbow", L2), ("wrist", L3)):
        total += math.radians(a[name])
        r += length * math.sin(total)
        y += length * math.cos(total)
        points.append((r * math.cos(yaw), y, -r * math.sin(yaw)))
    return points


def inverse_kinematics(yaw, r, y):
    """ตำแหน่งปลายมือ (มือชี้ลง) -> มุมข้อต่อ, คืน None ถ้าเอื้อมไม่ถึง"""
    h = y + L3 - BASE_H
    c = (r * r + h * h - L1 * L1 - L2 * L2) / (2 * L1 * L2)    # กฎของโคไซน์
    if r < 0 or abs(c) > 1:
        return None
    elbow = math.acos(c)
    shoulder = math.atan2(r, h) - math.atan2(L2 * math.sin(elbow), L1 + L2 * math.cos(elbow))
    a = {"base": yaw, "shoulder": math.degrees(shoulder), "elbow": math.degrees(elbow)}
    a["wrist"] = 180 - a["shoulder"] - a["elbow"]
    if any(not lo <= a[n] <= hi for n, (lo, hi) in LIMITS.items()):
        return None
    return a


def cylindrical(p):
    return [math.degrees(math.atan2(-p[2], p[0])), math.hypot(p[0], p[2]), p[1]]


def turn_to(current, target):
    """ผลต่างมุมในทางที่สั้นที่สุด"""
    return (target - current + 180) % 360 - 180


def on_belt(x, z):
    """จุด (x, z) อยู่บนแนวสายพานหรือไม่"""
    return SPAWN_X - 0.5 <= x <= PICK_X + 0.5 and abs(z - BELT_Z) < 0.5


# ============================ โลกจำลอง ============================
class World:
    def __init__(self):
        self.angles = {"base": 270.0, "shoulder": 20.0, "elbow": 70.0, "wrist": 90.0}
        self.boxes, self.sparks = [], []
        self.held = None
        self.score = self.wrong = self.shipped = 0
        self.belt_move = 0.0
        self.belt_on = True
        self.cooldown = 0.0
        self.queue = QUEUE                # จำนวนกล่องบนรางสูงสุด (โหมดมือ = จนเต็มราง)
        self.bag = []

    def tip(self):
        return forward_kinematics(self.angles)[-1]

    def spawn(self):
        if not self.bag:                       # สุ่มแบบครบทุกสีในแต่ละรอบ
            self.bag = random.sample(range(3), 3)
        self.boxes.append({"pos": [SPAWN_X, BELT_TOP + BOX / 2, BELT_Z], "color": self.bag.pop(),
                           "state": "belt", "vy": 0.0, "yaw": 0.0, "age": 0.0})

    def burst(self, pos, color, count=60):
        for _ in range(count):
            t, s = random.uniform(0, 2 * math.pi), random.uniform(0.5, 2.5)
            self.sparks.append([list(pos), [s * math.cos(t), random.uniform(1, 4), s * math.sin(t)],
                                color, random.uniform(0.5, 1.1)])

    def in_reach(self):
        tip = self.tip()
        near = [b for b in self.boxes if b["state"] != "held" and math.dist(b["pos"], tip) <= REACH]
        return min(near, key=lambda b: math.dist(b["pos"], tip), default=None)

    def toggle_grab(self):
        if self.held:
            self.held.update(state="falling", vy=0.0)
            self.held = None
            return
        box = self.in_reach()
        if box:
            if box["state"] == "sorted":          # หยิบออกจากพาเลท -> ไม่นับคะแนนแล้ว
                self.score -= 1
            box.update(state="held", offset=box["yaw"] - self.angles["base"])
            self.held = box

    def support(self, box):
        """ความสูงของพื้นผิวที่อยู่ใต้กล่อง"""
        x, y, z = box["pos"]
        top = 0.0
        if on_belt(x, z) and y > BELT_TOP:
            top = BELT_TOP
        for px, pz in PALLETS:
            if math.hypot(x - px, z - pz) < 0.55:
                top = max(top, PALLET_TOP)
        for other in self.boxes:
            ox, oy, oz = other["pos"]
            if other is not box and other["state"] != "held" and oy < y - 0.01 \
                    and abs(x - ox) < BOX * 0.9 and abs(z - oz) < BOX * 0.9:
                top = max(top, oy + BOX / 2)
        return top + BOX / 2

    def landed(self, box):
        x, y, z = box["pos"]
        if on_belt(x, z) and y < BELT_TOP + BOX / 2 + 0.05:
            box["state"] = "belt"               # วางลงบนราง -> รางพาไปต่อ
            return
        box["state"] = "rest"
        for i, (px, pz) in enumerate(PALLETS):
            if math.hypot(x - px, z - pz) < 0.55:
                if i == box["color"]:
                    box["state"] = "sorted"
                    self.score += 1
                    self.burst(box["pos"], COLORS[i])
                else:
                    self.wrong += 1

    def can_spawn(self):
        """ปากอุโมงค์ว่าง และคิวบนรางยังไม่เต็ม"""
        door = (SPAWN_X, BELT_TOP + BOX / 2, BELT_Z)
        clear = all(math.dist(b["pos"], door) > BOX + 0.2 for b in self.boxes)
        return clear and sum(b["state"] == "belt" for b in self.boxes) < self.queue

    def run_belt(self, dt):
        """เลื่อนกล่องบนราง: ไปได้ไกลสุดถึงจุดหยิบ หรือหยุดต่อท้ายกล่องที่ขวางอยู่ข้างหน้า"""
        self.belt_move += BELT_SPEED * dt
        lane = [b for b in self.boxes if b["state"] == "belt"]
        for box in sorted(lane, key=lambda b: -b["pos"][0]):     # คันหน้าสุดขยับก่อน
            x, y, z = box["pos"]
            limit = PICK_X
            for other in self.boxes:
                ox, oy, oz = other["pos"]
                if other is not box and ox > x and abs(oz - z) < BOX and abs(oy - y) < BOX * 0.9:
                    limit = min(limit, ox - BOX - 0.02)
            box["pos"][0] = max(x, min(limit, x + BELT_SPEED * dt))
            k = min(1.0, 5 * dt)                 # รางนำทางดันกล่องเข้ากลางและจัดให้ตรง
            box["pos"][2] += (BELT_Z - z) * k
            box["yaw"] += turn_to(box["yaw"], round(box["yaw"] / 90) * 90) * k

    def update(self, dt):
        if self.held:
            tip = self.tip()
            self.held["pos"] = [tip[0], max(tip[1], BOX / 2), tip[2]]
            self.held["yaw"] = self.angles["base"] + self.held["offset"]

        if self.belt_on:
            self.run_belt(dt)

        for box in sorted(self.boxes, key=lambda b: b["pos"][1]):
            if box["state"] in ("held", "belt"):
                continue
            floor = self.support(box)
            if box["pos"][1] > floor + 1e-3 and box["state"] != "falling":
                if box["state"] == "sorted":     # กล่องข้างล่างถูกดึงออก -> ร่วงลงมา
                    self.score -= 1
                box.update(state="falling", vy=0.0)
            if box["state"] == "falling":
                box["vy"] -= 9.8 * dt
                box["pos"][1] += box["vy"] * dt
                if box["pos"][1] <= floor:
                    box["pos"][1], box["vy"] = floor, 0.0
                    self.landed(box)

        # พาเลทครบ 3 ใบ -> ส่งออก
        for i in range(3):
            pile = [b for b in self.boxes if b["state"] == "sorted" and b["color"] == i]
            if len(pile) >= STACK:
                for b in pile:
                    b["age"] += dt
                if pile[0]["age"] > 1.2:
                    for b in pile:
                        self.burst(b["pos"], COLORS[i], 40)
                        self.boxes.remove(b)
                    self.shipped += 1

        self.cooldown -= dt
        if self.belt_on and self.cooldown <= 0 and self.can_spawn():
            self.spawn()
            self.cooldown = 1.0
        loose = [b for b in self.boxes if b["state"] == "rest"]
        if len(loose) > 8:
            self.boxes.remove(loose[0])

        for s in self.sparks:
            s[1][1] -= 7 * dt
            for k in range(3):
                s[0][k] += s[1][k] * dt
            s[3] -= dt
        self.sparks = [s for s in self.sparks if s[3] > 0 and s[0][1] > 0]


def reachable(start, end, steps=12):
    """เส้นทางตรงในพิกัดทรงกระบอก (yaw, r, y) แก้ IK ได้ทุกจุดหรือไม่"""
    turn = turn_to(start[0], end[0])
    for i in range(steps + 1):
        t = i / steps
        if inverse_kinematics(start[0] + turn * t, start[1] + (end[1] - start[1]) * t,
                              start[2] + (end[2] - start[2]) * t) is None:
            return False
    return True


def next_box(w, here):
    """เลือกกล่องที่จะหยิบ: กล่องที่วางทิ้งไว้ (พื้น/พาเลทผิดสี) ก่อน แล้วค่อยกล่องหัวแถวบนราง"""
    loose = sorted((b for b in w.boxes if b["state"] == "rest"), key=lambda b: -b["pos"][1])
    front = [b for b in w.boxes if b["state"] == "belt" and b["pos"][0] >= PICK_X - 0.01]
    for box in loose + front:
        spot = cylindrical(box["pos"])
        above = [spot[0], spot[1], HOVER]
        if reachable(here, above) and reachable(above, spot):
            return box
    return None


def stack_top(w, px, pz):
    """ความสูงด้านบนสุดของกองกล่องบนพาเลท (นับทุกกล่องที่อยู่บนนั้นจริง)"""
    top = PALLET_TOP
    for b in w.boxes:
        if b is not w.held and math.hypot(b["pos"][0] - px, b["pos"][2] - pz) < 0.55:
            top = max(top, b["pos"][1] + BOX / 2)
    return top


def auto_program(w):
    """สมองของโหมด AUTO (generator: หนึ่ง yield ต่อหนึ่งเฟรม)"""
    def tween(seconds, pose_at):
        t = 0.0
        while t < 1.0:
            dt = yield
            t = min(1.0, t + dt / seconds)
            pose = pose_at(t * t * (3 - 2 * t))                 # smoothstep
            if pose:
                w.angles.update(pose)

    def line(start, end, seconds):
        if list(start) == list(end):
            return
        turn = turn_to(start[0], end[0])
        yield from tween(seconds, lambda t: inverse_kinematics(
            start[0] + turn * t, start[1] + (end[1] - start[1]) * t,
            start[2] + (end[2] - start[2]) * t))

    pick = cylindrical((PICK_X, BELT_TOP + BOX / 2, BELT_Z))
    above_pick = [pick[0], pick[1], HOVER]
    begin, ready = dict(w.angles), inverse_kinematics(*above_pick)
    begin["base"] = ready["base"] - turn_to(begin["base"], ready["base"])
    yield from tween(0.8, lambda t: {n: begin[n] + (ready[n] - begin[n]) * t for n in JOINTS})
    here = above_pick

    while True:
        if w.held is None:
            box = next_box(w, here)
            if box is None:                    # ไม่มีอะไรให้หยิบ -> รอเหนือหัวราง
                yield from line(here, above_pick, 0.8)
                here = above_pick
                yield
                continue
            spot = cylindrical(box["pos"])
            above = [spot[0], spot[1], HOVER]
            yield from line(here, above, 0.8)
            yield from line(above, spot, 0.5)
            w.toggle_grab()
            yield from line(spot, above, 0.5)  # ยกขึ้นเสมอ ไม่ว่าจะหยิบติดหรือไม่
            here = above
            if w.held is None:
                continue
        color = w.held["color"]
        px, pz = PALLETS[color]
        place = cylindrical((px, stack_top(w, px, pz) + BOX / 2, pz))
        above_place = [place[0], place[1], HOVER]
        yield from line(here, above_place, 0.9)
        yield from line(above_place, place, 0.55)
        w.toggle_grab()
        yield from line(place, above_place, 0.45)
        here = above_place
        while sum(b["state"] == "sorted" and b["color"] == color for b in w.boxes) >= STACK:
            yield


# ============================ อุปกรณ์ในโรงงาน ============================
def bezier(p0, p1, p2, p3, t):
    """เส้นโค้ง Bezier กำลังสาม"""
    u = 1 - t
    return tuple(u**3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t**3 * d
                 for a, b, c, d in zip(p0, p1, p2, p3))


def tube(quad, a, b, radius):
    """ทรงกระบอกจากจุด a ไป b: หมุนแกน z ให้ชี้ตามเวกเตอร์ b - a"""
    dx, dy, dz = (q - p for p, q in zip(a, b))
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    if length < 1e-6:
        return
    glPushMatrix()
    glTranslatef(*a)
    if abs(dx) + abs(dy) > 1e-6:   # แกนหมุน = z x d, มุม = acos(dz / |d|)
        glRotatef(math.degrees(math.acos(dz / length)), -dy, dx, 0)
    elif dz < 0:
        glRotatef(180, 1, 0, 0)
    gluCylinder(quad, radius, radius, length, 10, 1)
    glPopMatrix()


def draw_cables_and_pistons(w, quad):
    elbow, wrist, _ = forward_kinematics(w.angles)
    shoulder = (0.0, BASE_H, 0.0)
    yaw = math.radians(w.angles["base"])
    out = (math.cos(yaw), 0.0, -math.sin(yaw))
    side = (math.sin(yaw), 0.0, math.cos(yaw))

    def move(p, s=0.0, o=0.0, up=0.0):
        return tuple(p[i] + side[i] * s + out[i] * o + (up if i == 1 else 0) for i in range(3))

    for sign in (-1, 1):                       # กระบอกไฮดรอลิกสองข้าง
        low = move((0, 0.4, 0), s=0.42 * sign, o=-0.45)
        high = move(tuple(a + (b - a) * 0.6 for a, b in zip(shoulder, elbow)), s=0.34 * sign)
        middle = tuple(a + (b - a) * 0.55 for a, b in zip(low, high))
        paint(0.16, 0.17, 0.2)
        tube(quad, low, middle, 0.085)
        paint(0.85, 0.88, 0.95)
        tube(quad, middle, high, 0.045)
    for start, end, s, color in ((shoulder, elbow, 0.36, (0.05, 0.05, 0.06)),
                                 (elbow, wrist, 0.3, (0.05, 0.05, 0.06)),
                                 (elbow, wrist, -0.3, (0.1, 0.5, 0.9))):
        p0, p3 = move(start, s=s), move(end, s=s)
        p1 = move(start, s=s * 1.5, up=0.65)
        p2 = move(end, s=s * 1.5, up=0.65)
        points = [bezier(p0, p1, p2, p3, i / 12) for i in range(13)]
        paint(*color)
        for a, b in zip(points, points[1:]):
            tube(quad, a, b, 0.04)


def draw_moving_parts(w, quad):
    # ลูกกลิ้งสายพาน หมุนตามระยะที่สายพานเลื่อน: มุม = ระยะ / รัศมี
    spin = math.degrees(w.belt_move / 0.11)
    for i in range(9):
        glPushMatrix()
        glTranslatef(SPAWN_X + i * 0.72, BELT_TOP - 0.2, BELT_Z)
        glRotatef(-spin, 0, 0, 1)
        paint(0.7, 0.73, 0.8)
        cylinder(quad, 0.11, 0.11, 1.04, "z")
        paint(0.1, 0.11, 0.13)
        block(0, 0, 0.53, 0.17, 0.035, 0.02)
        glPopMatrix()
    # เฟืองที่ฐาน หมุนตามแขน
    glPushMatrix()
    glRotatef(w.angles["base"], 0, 1, 0)
    paint(0.6, 0.63, 0.7)
    for i in range(24):
        glPushMatrix()
        glRotatef(i * 15, 0, 1, 0)
        block(0.8, 0.3, 0, 0.14, 0.09, 0.09)
        glPopMatrix()
    glPopMatrix()
    draw_cables_and_pistons(w, quad)


def draw_scenery(quad):
    """อุปกรณ์ที่ไม่ขยับ (เก็บเป็น display list ครั้งเดียว)"""
    steel, dark, yellow = (0.5, 0.54, 0.62), (0.12, 0.13, 0.16), (1.0, 0.75, 0.05)
    # อุโมงค์ป้อนกล่อง
    paint(*dark)
    for side in (-0.55, 0.55):
        block(SPAWN_X - 0.15, 0.8, BELT_Z + side, 1.1, 0.9, 0.12)
    block(SPAWN_X - 0.15, 1.3, BELT_Z, 1.1, 0.12, 1.22)
    paint(*yellow)
    block(SPAWN_X + 0.42, 1.3, BELT_Z, 0.06, 0.16, 1.26)
    for i in range(7):                                   # ม่านพลาสติก
        paint(0.15, 0.35, 0.45)
        block(SPAWN_X + 0.4, 1.12, BELT_Z - 0.42 + i * 0.14, 0.02, 0.22, 0.11)
    # ซุ้มสแกน
    paint(*steel)
    for side in (-0.62, 0.62):
        block(SCAN_X, 0.76, BELT_Z + side, 0.2, 1.52, 0.12)
        paint(*dark)
        block(SCAN_X, 0.04, BELT_Z + side, 0.4, 0.08, 0.3)
        paint(*steel)
    block(SCAN_X, 1.54, BELT_Z, 0.34, 0.16, 1.36)
    paint(*dark)
    block(SCAN_X, 1.44, BELT_Z, 0.18, 0.06, 0.8)
    # เสาไฟสัญญาณ
    paint(*dark)
    glPushMatrix()
    glTranslatef(LAMP[0], 0, LAMP[1])
    cylinder(quad, 0.22, 0.18, 0.08)
    paint(*steel)
    cylinder(quad, 0.04, 0.04, 1.0)
    glPopMatrix()
    # ตู้ควบคุม
    glPushMatrix()
    glTranslatef(4.2, 0, 1.9)
    glRotatef(-115, 0, 1, 0)
    paint(0.2, 0.24, 0.32)
    block(0, 0.45, 0, 1.2, 0.9, 0.6)
    paint(*yellow)
    block(0, 0.08, 0.31, 1.22, 0.1, 0.02)
    glTranslatef(0, 1.2, -0.05)
    glRotatef(-18, 1, 0, 0)
    paint(*dark)
    block(0, 0, 0, 1.1, 0.7, 0.1)
    paint(0.02, 0.18, 0.24)
    block(0, 0, 0.055, 0.98, 0.58, 0.01)
    for i, height in enumerate((0.15, 0.3, 0.22, 0.4, 0.34, 0.46)):   # กราฟบนจอ
        paint(0.2, 0.95, 0.9)
        block(-0.36 + i * 0.145, -0.25 + height / 2, 0.065, 0.09, height, 0.01)
    glPopMatrix()
    for i, color in enumerate(COLORS):
        paint(*color)
        block(3.85 + i * 0.02, 0.93, 1.55 + i * 0.22, 0.09, 0.06, 0.09)
    # ชั้นวางสินค้าด้านหลัง
    for rack_x in (-3.4, 2.6):
        paint(0.15, 0.4, 0.8)
        for dx in (-1.3, 1.3):
            for dz in (-0.35, 0.35):
                block(rack_x + dx, 1.25, -6.3 + dz, 0.09, 2.5, 0.09)
        for level, y in enumerate((0.35, 1.25, 2.15)):
            paint(1.0, 0.5, 0.08)
            block(rack_x, y, -6.3, 2.7, 0.08, 0.82)
            for i in range(4):
                if (i + level + int(rack_x)) % 4:
                    size = 0.42 + 0.06 * ((i * 7 + level) % 3)
                    paint(0.62, 0.45, 0.25)
                    block(rack_x - 0.95 + i * 0.63, y + 0.04 + size / 2, -6.3, size, size, size)
                    paint(0.9, 0.85, 0.7)
                    block(rack_x - 0.95 + i * 0.63, y + 0.04 + size / 2, -6.3 + size / 2,
                          0.18, 0.12, 0.01)
    # ถังสารเคมี
    for x, z, color in ((5.0, -3.2, (0.1, 0.45, 0.85)), (5.55, -2.55, (0.85, 0.2, 0.15)),
                        (4.8, -2.35, (0.1, 0.45, 0.85))):
        glPushMatrix()
        glTranslatef(x, 0, z)
        paint(*color)
        cylinder(quad, 0.32, 0.32, 0.9)
        paint(*steel)
        for y in (0.02, 0.43, 0.86):
            glPushMatrix()
            glTranslatef(0, y, 0)
            cylinder(quad, 0.34, 0.34, 0.05)
            glPopMatrix()
        glPopMatrix()
    # รั้วนิรภัย (เปิดด้านหน้าให้กล้องมองเห็น)
    fence = [((-6.4 + i * 1.22, -5.2), (-6.4 + (i + 1) * 1.22, -5.2)) for i in range(10)]
    for x in (-6.4, 5.8):
        fence += [((x, -5.2 + i * 1.3), (x, -5.2 + (i + 1) * 1.3)) for i in range(5)
                  if not (x < 0 and i in (5, 6))]
    for (x1, z1), (x2, z2) in fence:
        paint(*yellow)
        tube(quad, (x1, 0, z1), (x1, 0.85, z1), 0.05)
        tube(quad, (x2, 0, z2), (x2, 0.85, z2), 0.05)
        for y in (0.45, 0.8):
            tube(quad, (x1, y, z1), (x2, y, z2), 0.025)
    for x, z in BEACONS:
        paint(*dark)
        block(x, 0.92, z, 0.24, 0.14, 0.24)
    # น็อตรอบฐานหุ่นยนต์
    paint(*steel)
    for i in range(10):
        t = 2 * math.pi * i / 10
        glPushMatrix()
        glTranslatef(0.68 * math.cos(t), 0.24, 0.68 * math.sin(t))
        cylinder(quad, 0.055, 0.055, 0.07)
        glPopMatrix()


def build_scenery(quad):
    global SHADOW_PASS
    for shadow in (False, True):
        SCENERY[shadow] = glGenLists(1)
        SHADOW_PASS = shadow
        glNewList(SCENERY[shadow], GL_COMPILE)
        draw_scenery(quad)
        glEndList()
    SHADOW_PASS = False


def draw_floor_marks():
    """แถบเตือนลายเหลืองรอบพื้นที่ทำงาน (ใช้พิกัดเชิงขั้ว)"""
    glBegin(GL_QUADS)
    for i in range(72):
        if i % 2:
            continue
        a, b = 2 * math.pi * i / 72, 2 * math.pi * (i + 1) / 72
        glColor4f(1.0, 0.72, 0.05, 0.75)
        for r, t in ((3.8, a), (3.96, a), (3.96, b), (3.8, b)):
            glVertex3f(r * math.cos(t), 0.004, r * math.sin(t))
    glEnd()


def lamp_state(w):
    """0 = แดง (วางผิด), 1 = เหลือง (รอ), 2 = เขียว (กำลังทำงาน)"""
    if any(b["state"] == "rest" for b in w.boxes):
        return 0
    return 2 if w.held else 1


def draw_lamp(w, quad):
    colors = ((1.0, 0.15, 0.1), (1.0, 0.75, 0.05), (0.15, 1.0, 0.35))
    for i, color in enumerate(colors):
        k = 1.0 if i == lamp_state(w) else 0.25
        paint(*(c * k for c in color))
        glPushMatrix()
        glTranslatef(LAMP[0], 1.42 - i * 0.2, LAMP[1])
        cylinder(quad, 0.11, 0.11, 0.18)
        glPopMatrix()


def draw_effects(w, time):
    """ลำแสงเลเซอร์ ไฟหมุน และวงแหวนเรืองแสง (วาดแบบ additive)"""
    scanned = [b for b in w.boxes if abs(b["pos"][0] - SCAN_X) < 0.4
               and abs(b["pos"][2] - BELT_Z) < 0.4 and b["pos"][1] < 1.1]
    color = COLORS[scanned[0]["color"]] if scanned else (0.2, 0.8, 1.0)
    x = SCAN_X + (0.0 if scanned else 0.05 * math.sin(time * 4))
    glBegin(GL_TRIANGLES)                              # ม่านเลเซอร์
    glColor4f(*color, 0.7 if scanned else 0.3)
    glVertex3f(x, 1.41, BELT_Z)
    glColor4f(*color, 0.08)
    glVertex3f(x, BELT_TOP, BELT_Z - 0.4)
    glVertex3f(x, BELT_TOP, BELT_Z + 0.4)
    glEnd()
    glBegin(GL_LINES)
    glColor4f(*color, 1.0)
    top = BELT_TOP + (BOX if scanned else 0) + 0.01
    glVertex3f(x, top, BELT_Z - 0.38)
    glVertex3f(x, top, BELT_Z + 0.38)
    glEnd()

    def halo(cx, cy, cz, inner, outer, rgba):
        glBegin(GL_TRIANGLE_STRIP)
        for i in range(41):
            t = 2 * math.pi * i / 40
            glColor4f(*rgba)
            glVertex3f(cx + inner * math.cos(t), cy, cz + inner * math.sin(t))
            glColor4f(*rgba[:3], 0.0)
            glVertex3f(cx + outer * math.cos(t), cy, cz + outer * math.sin(t))
        glEnd()

    pulse = 0.35 + 0.15 * math.sin(time * 3)
    for (px, pz), c in zip(PALLETS, COLORS):
        halo(px, 0.012, pz, 0.6, 1.05, (*c, pulse))
    halo(0, 0.013, 0, 0.86, 1.35, (0.2, 0.8, 1.0, pulse))
    lamp = ((1.0, 0.15, 0.1), (1.0, 0.75, 0.05), (0.15, 1.0, 0.35))[lamp_state(w)]
    halo(LAMP[0], 1.51 - lamp_state(w) * 0.2, LAMP[1], 0.05, 0.35, (*lamp, 0.8))
    for i, (bx, bz) in enumerate(BEACONS):             # ไฟหมุนเตือน
        glBegin(GL_TRIANGLES)
        for k in (0, math.pi):
            t = time * 4 + k + i
            glColor4f(1.0, 0.45, 0.05, 0.8)
            glVertex3f(bx, 1.05, bz)
            glColor4f(1.0, 0.45, 0.05, 0.0)
            for d in (-0.22, 0.22):
                glVertex3f(bx + 1.6 * math.cos(t + d), 1.05, bz + 1.6 * math.sin(t + d))
        glEnd()


# ============================ การวาด ============================
def paint(r, g, b, a=1.0):
    if not SHADOW_PASS:
        glColor4f(r, g, b, a)


def cube(sx, sy, sz):
    glPushMatrix()
    glScalef(sx / 2, sy / 2, sz / 2)
    glBegin(GL_QUADS)
    for axis in range(3):
        for sign in (-1, 1):
            normal = [0, 0, 0]
            normal[axis] = sign
            glNormal3f(*normal)
            for u, v in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                p = [u, v]
                p.insert(axis, sign)
                glVertex3f(*p)
    glEnd()
    glPopMatrix()


def block(x, y, z, sx, sy, sz):
    glPushMatrix()
    glTranslatef(x, y, z)
    cube(sx, sy, sz)
    glPopMatrix()


def cylinder(quad, r1, r2, length, axis="y"):
    glPushMatrix()
    if axis == "y":
        glRotatef(-90, 1, 0, 0)
    else:                                   # ตามแกน z (แกนหมุนของข้อต่อ)
        glTranslatef(0, 0, -length / 2)
    gluCylinder(quad, r1, r2, length, 32, 1)
    gluQuadricOrientation(quad, GLU_INSIDE)
    gluDisk(quad, 0, r1, 32, 1)
    gluQuadricOrientation(quad, GLU_OUTSIDE)
    glTranslatef(0, 0, length)
    gluDisk(quad, 0, r2, 32, 1)
    glPopMatrix()


def axes():
    if not SHOW_AXES or SHADOW_PASS:
        return
    glPushAttrib(GL_ENABLE_BIT | GL_CURRENT_BIT)
    program = glGetIntegerv(GL_CURRENT_PROGRAM)
    glUseProgram(0)
    glDisable(GL_LIGHTING)
    glDisable(GL_DEPTH_TEST)
    glBegin(GL_LINES)
    for v in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
        glColor3f(*v)
        glVertex3f(0, 0, 0)
        glVertex3f(*(0.9 * c for c in v))
    glEnd()
    glUseProgram(program)
    glPopAttrib()


def hinge(quad, radius, width):
    paint(0.16, 0.17, 0.2)
    cylinder(quad, radius, radius, width, "z")
    paint(0.2, 0.9, 1.0)
    cylinder(quad, radius * 0.45, radius * 0.45, width + 0.06, "z")
    axes()


def draw_arm(w, quad):
    """Hierarchical transform: ข้อต่อลูกรับการแปลงของข้อต่อแม่"""
    a = w.angles
    paint(0.2, 0.22, 0.27)
    cylinder(quad, 0.85, 0.75, 0.25)
    glPushMatrix()
    glRotatef(a["base"], 0, 1, 0)
    paint(0.95, 0.62, 0.1)
    cylinder(quad, 0.55, 0.38, BASE_H - 0.1)

    glTranslatef(0, BASE_H, 0)
    glRotatef(-a["shoulder"], 0, 0, 1)
    for length, r1, r2, angle in ((L1, 0.22, 0.17, "elbow"), (L2, 0.17, 0.13, "wrist")):
        hinge(quad, r1 + 0.09, r1 * 2 + 0.2)
        paint(0.97, 0.66, 0.12)
        cylinder(quad, r1, r2, length)
        paint(0.16, 0.17, 0.2)
        glPushMatrix()
        glTranslatef(0, length * 0.5, 0)
        cylinder(quad, r1 * 1.12, r1 * 1.07, 0.12)
        glPopMatrix()
        glTranslatef(0, length, 0)
        glRotatef(-a[angle], 0, 0, 1)

    hinge(quad, 0.19, 0.42)
    paint(0.8, 0.82, 0.88)
    cylinder(quad, 0.11, 0.1, L3 - 0.35)
    gap = BOX / 2 + (0.05 if w.held else 0.15)
    glTranslatef(0, L3 - 0.35, 0)
    paint(0.16, 0.17, 0.2)
    cube(0.2, 0.1, gap * 2 + 0.12)
    paint(0.8, 0.82, 0.88)
    for side in (-1, 1):
        block(0, 0.25, side * gap, 0.18, 0.5, 0.08)
    glPopMatrix()


def draw_factory(w, quad):
    # สายพาน
    length = PICK_X + 0.5 - (SPAWN_X - 0.5)
    middle = (PICK_X + 0.5 + SPAWN_X - 0.5) / 2
    paint(0.12, 0.13, 0.15)
    block(middle, BELT_TOP - 0.08, BELT_Z, length, 0.14, 0.8)
    paint(0.55, 0.58, 0.65)
    for side in (-0.45, 0.45):
        block(middle, BELT_TOP - 0.04, BELT_Z + side, length, 0.16, 0.08)
    for i in range(4):
        for side in (-0.35, 0.35):
            block(SPAWN_X + i * 1.9, 0.18, BELT_Z + side, 0.1, 0.36, 0.1)
    paint(0.3, 0.32, 0.37)
    x = SPAWN_X - 0.4 + (w.belt_move % 0.4)
    while x < PICK_X + 0.45:
        block(x, BELT_TOP - 0.005, BELT_Z, 0.08, 0.02, 0.78)
        x += 0.4
    paint(1.0, 0.8, 0.1)
    block(PICK_X + 0.55, BELT_TOP + 0.02, BELT_Z, 0.1, 0.25, 0.98)
    # พาเลทสี
    for (px, pz), color in zip(PALLETS, COLORS):
        paint(*color)
        glPushMatrix()
        glTranslatef(px, 0, pz)
        cylinder(quad, 0.62, 0.58, PALLET_TOP)
        paint(*(c * 0.25 for c in color))
        glTranslatef(0, 0.005, 0)
        cylinder(quad, 0.45, 0.45, PALLET_TOP)
        glPopMatrix()


def draw_boxes(w):
    near = None if w.held else w.in_reach()
    for box in w.boxes:
        color = COLORS[box["color"]]
        if box is near:
            color = tuple(min(1.0, c + 0.35) for c in color)
        glPushMatrix()
        glTranslatef(*box["pos"])
        glRotatef(box["yaw"], 0, 1, 0)
        paint(*color)
        cube(BOX, BOX, BOX)
        paint(0.95, 0.95, 0.9)                 # แถบเทปบนกล่อง
        block(0, BOX / 2, 0, BOX + 0.01, 0.015, 0.1)
        glPopMatrix()


def draw_objects(w, quad):
    draw_factory(w, quad)
    draw_arm(w, quad)
    draw_boxes(w)
    draw_moving_parts(w, quad)
    draw_lamp(w, quad)
    glCallList(SCENERY[SHADOW_PASS])


VERTEX = """
#version 120
varying vec3 n, p;
void main() {
    n = gl_NormalMatrix * gl_Normal;
    p = vec3(gl_ModelViewMatrix * gl_Vertex);
    gl_FrontColor = gl_Color;
    gl_Position = gl_ModelViewProjectionMatrix * gl_Vertex;
}
"""
FRAGMENT = """
#version 120
varying vec3 n, p;
void main() {
    vec3 N = normalize(n), V = normalize(-p);
    if (dot(N, V) < 0.0) N = -N;
    vec3 L = normalize(gl_LightSource[0].position.xyz - p);
    vec3 H = normalize(L + V);                               // Blinn-Phong
    float diffuse = max(dot(N, L), 0.0);
    float specular = pow(max(dot(N, H), 0.0), 64.0);
    float rim = pow(1.0 - max(dot(N, V), 0.0), 3.0);
    vec3 c = gl_Color.rgb * (0.28 + 0.78 * diffuse)
           + vec3(0.55) * specular + vec3(0.12, 0.3, 0.55) * rim;
    gl_FragColor = vec4(c, gl_Color.a);
}
"""


class Renderer:
    def __init__(self):
        self.quad = gluNewQuadric()
        self.font = pygame.font.SysFont("consolas,couriernew,monospace", 15, bold=True)
        try:
            self.shader = compileProgram(compileShader(VERTEX, GL_VERTEX_SHADER),
                                         compileShader(FRAGMENT, GL_FRAGMENT_SHADER))
        except Exception as error:         # การ์ดจอไม่รองรับ ใช้แสงแบบเดิม
            print("shader disabled:", error)
            self.shader = 0
        build_scenery(self.quad)
        glEnable(GL_DEPTH_TEST)
        glEnable(GL_LIGHT0)
        glEnable(GL_COLOR_MATERIAL)
        glEnable(GL_NORMALIZE)
        glLightfv(GL_LIGHT0, GL_AMBIENT, (0.35, 0.35, 0.38, 1.0))

    def lit(self, use_shader):
        glEnable(GL_LIGHTING)
        glUseProgram(self.shader if use_shader else 0)

    def unlit(self):
        glUseProgram(0)
        glDisable(GL_LIGHTING)

    def background(self):
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()
        glDisable(GL_DEPTH_TEST)
        glBegin(GL_QUADS)
        for x, y, c in ((-1, -1, (0.02, 0.02, 0.05)), (1, -1, (0.02, 0.02, 0.05)),
                        (1, 1, (0.1, 0.16, 0.3)), (-1, 1, (0.1, 0.16, 0.3))):
            glColor3f(*c)
            glVertex2f(x, y)
        glEnd()
        glEnable(GL_DEPTH_TEST)

    def camera(self, w, cam):
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        gluPerspective(45, WIDTH / HEIGHT, 0.1, 100)
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()
        mode = CAMERAS[cam["mode"]]
        if mode in ("ORBIT", "CINEMATIC"):
            yaw, pitch, dist = cam["yaw"], cam["pitch"], cam["dist"]
            if mode == "CINEMATIC":
                t = cam["time"]
                yaw, pitch, dist = t * 12, 24 + 10 * math.sin(t * 0.23), 11 + 2 * math.sin(t * 0.31)
            glTranslatef(0, -0.6, -dist)
            glRotatef(pitch, 1, 0, 0)
            glRotatef(yaw, 0, 1, 0)
        elif mode == "TOP":
            gluLookAt(0, 13, 0, 0, 0, 0, 0, 0, -1)
        else:
            tip, yaw = w.tip(), math.radians(w.angles["base"])
            eye = (tip[0] + 2.5 * math.sin(yaw) + 1.8 * math.cos(yaw), tip[1] + 2.2,
                   tip[2] + 2.5 * math.cos(yaw) - 1.8 * math.sin(yaw))
            gluLookAt(*eye, *tip, 0, 1, 0)

    def floor(self, alpha):
        glColor4f(0.08, 0.1, 0.15, alpha)
        glBegin(GL_QUADS)
        for x, z in ((-8, -8), (-8, 8), (8, 8), (8, -8)):
            glVertex3f(x, 0, z)
        glEnd()

    def draw(self, w, cam, trail, shader_on, effects):
        global SHADOW_PASS
        glDepthMask(GL_TRUE)
        glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT | GL_STENCIL_BUFFER_BIT)
        self.unlit()
        self.background()
        self.camera(w, cam)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)

        if effects:
            # 1) ทำเครื่องหมายบริเวณพื้นใน stencil buffer
            glEnable(GL_STENCIL_TEST)
            glStencilFunc(GL_ALWAYS, 1, 0xFF)
            glStencilOp(GL_KEEP, GL_KEEP, GL_REPLACE)
            glColorMask(False, False, False, False)
            glDepthMask(GL_FALSE)
            self.floor(1)
            glColorMask(True, True, True, True)
            glDepthMask(GL_TRUE)
            # 2) ภาพสะท้อน = วาดฉากกลับหัวด้วย Scale(1, -1, 1)
            glStencilFunc(GL_EQUAL, 1, 0xFF)
            glStencilOp(GL_KEEP, GL_KEEP, GL_KEEP)
            glPushMatrix()
            glScalef(1, -1, 1)
            glLightfv(GL_LIGHT0, GL_POSITION, (*LIGHT, 1.0))
            self.lit(shader_on)
            draw_objects(w, self.quad)
            self.unlit()
            glPopMatrix()

        # 3) พื้นกึ่งโปร่งใส + เส้นตาราง
        glDepthMask(GL_FALSE)
        self.floor(0.8 if effects else 1.0)
        glColor4f(0.25, 0.6, 0.9, 0.22)
        glBegin(GL_LINES)
        for i in range(-8, 9):
            for v in ((i, -8), (i, 8), (-8, i), (8, i)):
                glVertex3f(v[0], 0.002, v[1])
        glEnd()
        draw_floor_marks()

        # 4) เงา: ฉายวัตถุจากแหล่งแสงลงระนาบ y = 0
        if effects:
            lx, ly, lz = LIGHT
            glStencilOp(GL_KEEP, GL_KEEP, GL_INCR)     # กันเงาซ้อนจนเข้มเกิน
            glDisable(GL_DEPTH_TEST)
            glPushMatrix()
            glMultMatrixf((ly, 0, 0, 0, -lx, 0, -lz, -1, 0, 0, ly, 0, 0, 0, 0, ly))
            glColor4f(0, 0, 0, 0.45)
            SHADOW_PASS = True
            draw_objects(w, self.quad)
            SHADOW_PASS = False
            glPopMatrix()
            glEnable(GL_DEPTH_TEST)
            glDisable(GL_STENCIL_TEST)
        glDepthMask(GL_TRUE)

        # 5) ฉากจริง
        glLightfv(GL_LIGHT0, GL_POSITION, (*LIGHT, 1.0))
        self.lit(shader_on)
        draw_objects(w, self.quad)
        self.unlit()
        self.glow(w, trail, cam["time"])

    def glow(self, w, trail, time):
        """แสงเรืองแบบ additive blending"""
        glBlendFunc(GL_SRC_ALPHA, GL_ONE)
        glDepthMask(GL_FALSE)
        tip = w.tip()
        glLineWidth(2)
        draw_effects(w, time)
        glBegin(GL_LINES)
        glColor4f(0.3, 0.9, 1.0, 0.6)
        glVertex3f(*tip)
        glVertex3f(tip[0], 0.01, tip[2])
        glEnd()
        glBegin(GL_LINE_LOOP)
        for i in range(40):
            t = 2 * math.pi * i / 40
            glVertex3f(tip[0] + 0.25 * math.cos(t), 0.01, tip[2] + 0.25 * math.sin(t))
        glEnd()
        glBegin(GL_LINE_STRIP)
        for i, p in enumerate(trail):
            glColor4f(0.2, 0.8, 1.0, i / len(trail))
            glVertex3f(*p)
        glEnd()
        for size, alpha in ((12, 0.2), (4, 1.0)):
            glPointSize(size)
            glBegin(GL_POINTS)
            for pos, _, color, life in w.sparks:
                glColor4f(*color, alpha * min(1.0, life * 2))
                glVertex3f(*pos)
            glEnd()
        glLineWidth(1)
        glDepthMask(GL_TRUE)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)

    def panel(self, lines, x, top):
        surfaces = [self.font.render(t, True, (225, 240, 255)) for t in lines]
        width = max(s.get_width() for s in surfaces) + 20
        height = sum(s.get_height() for s in surfaces) + 16
        board = pygame.Surface((width, height), pygame.SRCALPHA)
        board.fill((10, 18, 34, 190))
        y = 8
        for s in surfaces:
            board.blit(s, (10, y))
            y += s.get_height()
        if x < 0:                                   # ชิดขวา
            x = WIDTH - width + x
        glDisable(GL_DEPTH_TEST)
        glWindowPos2d(x, top - height)
        glDrawPixels(width, height, GL_RGBA, GL_UNSIGNED_BYTE,
                     pygame.image.tostring(board, "RGBA", True))
        glEnable(GL_DEPTH_TEST)

    def hud(self, w, mode, cam, show_math):
        self.panel([f"ROBOT SORTING FACTORY   [{mode}]  camera: {CAMERAS[cam['mode']]}",
                    f"sorted {w.score}   wrong {w.wrong}   pallets shipped {w.shipped}"
                    f"   belt {'ON' if w.belt_on else 'OFF'}",
                    "1 AUTO  2 MANUAL  T belt  C camera  P shader  G effects",
                    "M math  X axes  V trail  SPACE grab  R reset"], 12, HEIGHT - 12)
        if not show_math:
            return
        a, tip = w.angles, w.tip()
        self.panel(["JOINT ANGLES (deg)",
                    *(f"  {n:<9}{a[n] % 360 if n == 'base' else a[n]:8.1f}" for n in JOINTS),
                    "", "FORWARD KINEMATICS",
                    "  r = sum Li sin(t1+..+ti)",
                    "  y = H + sum Li cos(t1+..+ti)",
                    "  x = r cos(base)  z = -r sin(base)",
                    f"  tip ({tip[0]:5.2f}, {tip[1]:5.2f}, {tip[2]:5.2f})",
                    "", "INVERSE KINEMATICS",
                    "  cos t2 = (r2+h2-L1^2-L2^2)/(2 L1 L2)",
                    f"  cos t2 = {math.cos(math.radians(a['elbow'])):.3f}"], -12, HEIGHT - 12)


def open_window():
    pygame.display.gl_set_attribute(GL_STENCIL_SIZE, 8)
    pygame.display.gl_set_attribute(GL_MULTISAMPLEBUFFERS, 1)    # ลดรอยหยัก
    pygame.display.gl_set_attribute(GL_MULTISAMPLESAMPLES, 4)
    try:
        pygame.display.set_mode((WIDTH, HEIGHT), DOUBLEBUF | OPENGL)
    except pygame.error:
        pygame.display.gl_set_attribute(GL_MULTISAMPLEBUFFERS, 0)
        pygame.display.gl_set_attribute(GL_MULTISAMPLESAMPLES, 0)
        pygame.display.set_mode((WIDTH, HEIGHT), DOUBLEBUF | OPENGL)
    pygame.display.set_caption("Robot Sorting Factory - Graphic Math Final")


def main():
    global SHOW_AXES
    pygame.init()
    open_window()
    view = Renderer()
    clock = pygame.time.Clock()
    cam = {"yaw": -20.0, "pitch": 30.0, "dist": 12.0, "mode": 0, "time": 0.0}
    shader_on = effects = True
    show_math = show_trail = False
    speed = 1.0
    ik_keys = {K_a: (0, 70), K_d: (0, -70), K_w: (1, 1.8), K_s: (1, -1.8),
               K_q: (2, 1.8), K_e: (2, -1.8)}

    def start_auto(world):
        program = auto_program(world)
        next(program)
        return program

    world = World()
    mode, program, target, trail = "AUTO", start_auto(world), None, []

    running = True
    while running:
        dt = min(clock.tick(60) / 1000, 0.05)
        cam["time"] += dt
        for event in pygame.event.get():
            if event.type == QUIT or (event.type == KEYDOWN and event.key == K_ESCAPE):
                running = False
            elif event.type == KEYDOWN:
                k = event.key
                if k == K_1 and mode != "AUTO":
                    mode, program = "AUTO", start_auto(world)
                    world.belt_on, world.queue = True, QUEUE
                elif k == K_2 and mode != "MANUAL":   # เข้าโหมดมือ: สายพานหยุดรอ กด T เพื่อเดิน
                    world.belt_on, world.queue = False, 99
                    mode, target = "MANUAL", cylindrical(world.tip())
                    if inverse_kinematics(*target) is None:
                        target = [world.angles["base"], 2.4, 1.8]
                elif k == K_t and mode != "AUTO":
                    world.belt_on = not world.belt_on
                    if world.belt_on and world.can_spawn():   # กดเปิดแล้วปล่อยกล่องออกมาทันที
                        world.spawn()
                        world.cooldown = 1.0
                elif k == K_r:
                    world, trail = World(), []
                    mode, program = "AUTO", start_auto(world)
                elif k == K_SPACE and mode != "AUTO":
                    world.toggle_grab()
                elif k == K_c:
                    cam["mode"] = (cam["mode"] + 1) % len(CAMERAS)
                elif k == K_p:
                    shader_on = not shader_on
                elif k == K_g:
                    effects = not effects
                elif k == K_m:
                    show_math = not show_math
                elif k == K_x:
                    SHOW_AXES = not SHOW_AXES
                elif k == K_v:
                    show_trail, trail = not show_trail, []
                elif k in (K_EQUALS, K_PLUS, K_KP_PLUS):
                    speed = min(3.0, speed + 0.5)
                elif k in (K_MINUS, K_KP_MINUS):
                    speed = max(0.5, speed - 0.5)
            elif event.type == MOUSEMOTION and event.buttons[0]:
                cam["yaw"] += event.rel[0] * 0.4
                cam["pitch"] = max(8, min(89, cam["pitch"] + event.rel[1] * 0.4))
            elif event.type == MOUSEWHEEL:
                cam["dist"] = max(6, min(22, cam["dist"] - event.y * 0.8))

        pressed = pygame.key.get_pressed()
        sim_dt = dt
        if mode == "AUTO":
            sim_dt = dt * speed
            program.send(sim_dt)
        else:                                   # MANUAL: ขยับตำแหน่งมือ -> IK หามุม
            for key, (i, rate) in ik_keys.items():
                if pressed[key]:
                    new = list(target)
                    new[i] += rate * dt
                    if new[2] >= BOX / 2 and inverse_kinematics(*new):
                        target = new
            goal = inverse_kinematics(*target)
            for n in JOINTS:
                diff = goal[n] - world.angles[n]
                if n == "base":
                    diff = turn_to(world.angles[n], goal[n])
                world.angles[n] += max(-180 * dt, min(180 * dt, diff))

        world.update(sim_dt)
        if show_trail:
            trail = (trail + [world.tip()])[-300:]
        view.draw(world, cam, trail, shader_on, effects)
        view.hud(world, mode, cam, show_math)
        pygame.display.flip()

    pygame.quit()


if __name__ == "__main__":
    main()

