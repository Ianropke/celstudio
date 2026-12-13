from PIL import Image, ImageDraw, ImageFilter, ImageFont
S=1024
def lerp(a,b,t): return tuple(int(a[i]+(b[i]-a[i])*t) for i in range(3))
img=Image.new("RGBA",(S,S),(0,0,0,0))
# bg gradient squircle
g=Image.new("RGBA",(S,S))
gd=ImageDraw.Draw(g)
for y in range(S): gd.line([(0,y),(S,y)],fill=lerp((44,38,32),(20,18,15),y/S)+(255,))
m=Image.new("L",(S,S),0); ImageDraw.Draw(m).rounded_rectangle((64,64,S-64,S-64),radius=210,fill=255)
img.paste(g,(0,0),m)
d=ImageDraw.Draw(img)
# glow
glow=Image.new("RGBA",(S,S),(0,0,0,0)); ImageDraw.Draw(glow).ellipse((250,250,774,774),fill=(229,154,56,120))
glow=glow.filter(ImageFilter.GaussianBlur(90)); img=Image.alpha_composite(img,glow)
# cel sheets (stacked frames)
d=ImageDraw.Draw(img)
for i,(dx,dy,a) in enumerate([(-70,60,90),(-35,30,160),(0,0,255)]):
    box=(250+dx,270+dy,730+dx,690+dy)
    d.rounded_rectangle(box,radius=36,fill=(244,239,230,a),outline=(229,154,56,a),width=10)
# punch holes on top sheet
for x in (330,512,694): d.ellipse((x-16,292,x+16,324),fill=(40,34,28,255))
# draw a hand-inked "C" curve + spark on top sheet
d.arc((330,370,690,640),start=40,end=320,fill=(26,22,18,255),width=44)
for ang in (40,320):
    import math
    cx,cy,r=510,505,180
    x=cx+r*math.cos(math.radians(ang)); y=cy+r*math.sin(math.radians(ang))
    d.ellipse((x-22,y-22,x+22,y+22),fill=(26,22,18,255))
d.ellipse((540,478,600,538),fill=(229,154,56,255))
img.save("icon_1024.png")
img.save("CelStudio.icns",format="ICNS",sizes=[(16,16),(32,32),(64,64),(128,128),(256,256),(512,512),(1024,1024)])
