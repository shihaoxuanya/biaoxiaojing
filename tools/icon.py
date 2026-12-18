"""Vector application icon, based on the brand glyph in index.html."""
from PIL import Image, ImageDraw
from pathlib import Path
mask=Image.new('L',(512,512))
m=ImageDraw.Draw(mask)
m.polygon([(256,8),(475,97),(475,238),(468,294),(450,343),(430,375),(399,410),(360,446),(318,474),(256,504),(194,474),(152,446),(113,410),(82,375),(62,343),(44,294),(37,238),(37,97)],255)
im=Image.new('RGBA',mask.size)
d=ImageDraw.Draw(im)
for y in range(512):
    k=y/511.
    d.line((0,y,511,y),(round(77-54*k),round(164-90*k),round(255-43*k),255))
im.putalpha(mask)
points=[(145,242),(218,316),(365,164)]
d.line(points,fill='white',width=51,joint='curve')
for x,y in points:d.ellipse((x-25,y-25,x+25,y+25),fill='white')
im.save(Path(__file__).resolve().parents[1]/'desktop'/'shield.ico',sizes=[(i,i) for i in [16,20,24,32,40,48,64,128,256]])
