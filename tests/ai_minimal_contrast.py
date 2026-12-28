"""Sandbox: change a decision only on an identifiable minimal contrast."""
import re

REQUEST = re.compile(r"^(?:请问|请说明|我想知道)?(?:如何|怎样|怎么)(.{4,})$")
AMOUNT = re.compile(r"([0-9]+)(岁|字|个月|天|元|人|年)")
SLOTS = (("不需要","需要"),("不得","必须"),("不必","必须"),
         ("男性","女性"),("干预组","对照组"),("第一章","第二章"))
ROLES = ("作者","编辑","导师","学生","甲方","乙方","收款方","付款方")


def change(a,b,base):
    if a==b:
        return True
    left,right=REQUEST.fullmatch(a),REQUEST.fullmatch(b)
    if left and right and left[1]==right[1]:
        return True
    if not base:
        return False
    ma,mb=list(AMOUNT.finditer(a)),list(AMOUNT.finditer(b))
    if len(ma)==len(mb)==1 and ma[0][2]==mb[0][2] and int(ma[0][1])!=int(mb[0][1]):
        if AMOUNT.sub("#",a)==AMOUNT.sub("#",b):
            return False
    for x,y in SLOTS:
        for s,t in ((a,b),(b,a)):
            if s.count(x)==1 and s.replace(x,y)==t:
                return False
    for left in ROLES:
        for right in ROLES:
            if left!=right and left+"向"+right in a and a.replace(left+"向"+right,right+"向"+left,1)==b:
                return False
    return base
