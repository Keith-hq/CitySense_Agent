"""Build the review PDF from Markdown and rendered local PlantUML diagrams."""
from pathlib import Path
from html import escape
import io

from markdown_it import MarkdownIt
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, A3, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from pypdf import PdfReader, PdfWriter

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'CitySense_完整设计方案_PartII.pdf'
pdfmetrics.registerFont(TTFont('YaHei', 'C:/Windows/Fonts/msyh.ttc', subfontIndex=0))
pdfmetrics.registerFont(TTFont('YaHei-Bold', 'C:/Windows/Fonts/msyhbd.ttc', subfontIndex=0))
pdfmetrics.registerFontFamily('YaHei', normal='YaHei', bold='YaHei-Bold', italic='YaHei', boldItalic='YaHei-Bold')
INK = colors.HexColor('#142B42')
TEAL = colors.HexColor('#007D83')
MUTED = colors.HexColor('#4C6072')
styles = {
    'body': ParagraphStyle('body', fontName='YaHei', fontSize=9.3, leading=15, textColor=INK, spaceAfter=7, wordWrap='CJK'),
    'h1': ParagraphStyle('h1', fontName='YaHei-Bold', fontSize=19, leading=27, textColor=INK, spaceBefore=8, spaceAfter=14, keepWithNext=True, wordWrap='CJK'),
    'h2': ParagraphStyle('h2', fontName='YaHei-Bold', fontSize=14, leading=21, textColor=TEAL, spaceBefore=15, spaceAfter=9, keepWithNext=True, wordWrap='CJK'),
    'h3': ParagraphStyle('h3', fontName='YaHei-Bold', fontSize=11, leading=17, textColor=INK, spaceBefore=12, spaceAfter=7, keepWithNext=False, wordWrap='CJK'),
    'h4': ParagraphStyle('h4', fontName='YaHei-Bold', fontSize=10, leading=16, textColor=INK, spaceBefore=8, spaceAfter=5, keepWithNext=True, wordWrap='CJK'),
    'cell': ParagraphStyle('cell', fontName='YaHei', fontSize=8.1, leading=12.5, textColor=INK, wordWrap='CJK'),
    'headcell': ParagraphStyle('headcell', fontName='YaHei-Bold', fontSize=8.1, leading=12.5, textColor=colors.white, wordWrap='CJK'),
}

def inline(token):
    output=[]
    for child in token.children or []:
        kind=child.type
        if kind in ('text','code_inline'): output.append(escape(child.content))
        elif kind in ('softbreak','hardbreak'): output.append('<br/>')
        elif kind=='strong_open': output.append('<b>')
        elif kind=='strong_close': output.append('</b>')
        elif kind=='em_open': output.append('<i>')
        elif kind=='em_close': output.append('</i>')
        elif kind=='link_open':
            target=child.attrGet('href') or ''
            output.append('<link href="'+escape(target,quote=True)+'" color="#006E77">')
        elif kind=='link_close': output.append('</link>')
        elif kind=='html_inline' and child.content.lower().startswith('<br'): output.append('<br/>')
        elif kind=='image': output.append(escape(child.content))
    return ''.join(output)

def markdown_story(path):
    tokens=MarkdownIt('commonmark').enable('table').parse(path.read_text(encoding='utf-8'))
    flow=[]; index=0; list_depth=0; item_pending=False
    while index<len(tokens):
        t=tokens[index]
        if t.type in ('bullet_list_open','ordered_list_open'): list_depth+=1
        elif t.type in ('bullet_list_close','ordered_list_close'): list_depth-=1
        elif t.type=='list_item_open': item_pending=True
        elif t.type=='heading_open':
            flow.append(Paragraph(inline(tokens[index+1]),styles.get(t.tag,styles['h4']))); index+=2
        elif t.type=='paragraph_open':
            content=inline(tokens[index+1])
            if list_depth and item_pending: content='• '+content; item_pending=False
            flow.append(Paragraph(content,styles['body'])); index+=2
        elif t.type=='table_open':
            rows=[]; row=[]; is_head=False; index+=1
            while tokens[index].type!='table_close':
                q=tokens[index]
                if q.type=='thead_open': is_head=True
                elif q.type=='thead_close': is_head=False
                elif q.type=='tr_open': row=[]
                elif q.type=='inline': row.append(Paragraph(inline(q),styles['headcell' if is_head else 'cell']))
                elif q.type=='tr_close': rows.append(row)
                index+=1
            n=len(rows[0]); usable=A4[0]-76
            proportions={2:[.25,.75],3:[.20,.43,.37],4:[.16,.29,.27,.28]}.get(n,[1/n]*n)
            table=Table(rows,colWidths=[usable*p for p in proportions],repeatRows=1,hAlign='LEFT')
            table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),INK),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#F2F6F8')]),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),7),('RIGHTPADDING',(0,0),(-1,-1),7),('TOPPADDING',(0,0),(-1,-1),7),('BOTTOMPADDING',(0,0),(-1,-1),7),('LINEBELOW',(0,0),(-1,0),.5,INK),('LINEBELOW',(0,1),(-1,-1),.3,colors.HexColor('#D6E0E7'))]))
            flow.extend([table,Spacer(1,10)])
        elif t.type=='fence': flow.append(Paragraph(escape(t.content).replace('\n','<br/>'),styles['cell']))
        index+=1
    return flow

def page_footer(c,doc):
    c.saveState(); w,h=A4
    c.setStrokeColor(colors.HexColor('#D6E0E7')); c.line(38,h-34,w-38,h-34)
    c.setFont('YaHei',7.5); c.setFillColor(MUTED)
    c.drawString(38,h-27,'CITYSENSE · PART II · 设计提交稿 / 2026-11-20')
    c.drawString(38,23,'所有容量与服务目标均为提案，尚未验证。'); c.drawRightString(w-38,23,str(doc.page))
    c.restoreState()

def main():
    body=io.BytesIO()
    doc=SimpleDocTemplate(body,pagesize=A4,rightMargin=38,leftMargin=38,topMargin=50,bottomMargin=42,title='CitySense 完整设计方案 · Part II',author='CitySense 设计审阅包')
    flow=[]
    for n,name in enumerate(['CitySense_项目设计方案_PartII.md','Design_summary_500_words.md','annotated_references.md']):
        if n == 2: flow.append(PageBreak())
        flow.extend(markdown_story(ROOT/name))
    doc.build(flow,onFirstPage=page_footer,onLaterPages=page_footer)
    writer=PdfWriter(); writer.append(PdfReader(body))
    diagrams=['logical_architecture','deployment','domain_class','approval_sequence']
    included=[]
    for name in diagrams:
        path=ROOT/'models'/f'{name}.png'
        if not path.exists() or path.stat().st_size == 0: continue
        buf=io.BytesIO(); size=landscape(A3); c=canvas.Canvas(buf,pagesize=size); w,h=size
        c.setFillColor(INK); c.setFont('YaHei-Bold',15); c.drawString(30,h-30,f'附图 · {name}')
        image=ImageReader(str(path)); iw,ih=image.getSize(); factor=min((w-60)/iw,(h-95)/ih)
        dw,dh=iw*factor,ih*factor; c.drawImage(image,(w-dw)/2,45+(h-95-dh)/2,width=dw,height=dh,mask='auto')
        c.setFont('YaHei',8); c.setFillColor(MUTED); c.drawString(30,23,'设计提案 · 独立源文件与高清PNG/SVG见 models/ · A3横向图页可放大阅读')
        c.showPage(); c.save(); writer.append(PdfReader(buf)); included.append(name)
    writer.add_metadata({'/Title':'CitySense 完整设计方案 · Part II','/Author':'CitySense 设计审阅包','/Subject':'Requirements, architecture, ADRs, capacity, models, UX and PoC proposal'})
    with OUT.open('wb') as handle: writer.write(handle)
    print(f'{OUT.name}: {len(writer.pages)} pages; diagrams: {included}')

if __name__=='__main__': main()
