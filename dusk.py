import csv
import ctypes
import json
import math
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import chart
import time

BASE = Path(__file__).resolve().parent
NAV, PAPER, INK, MUTED = '#191922', '#22222e', '#f4eee6', '#b3adbf'
GOLD, GRID, UP, DOWN = '#e9c890', '#393746', '#ffa293', '#86dbc0'
PERIODS = {'day': '当日分时', 'week': '近一周', 'month': '近一月'}


def series(raw, mode):
    points = sorted({t: p for t, p in raw if isinstance(p, (float, int))
                     and math.isfinite(p) and p > 0}.items())
    if mode == 'week':
        return points[-5:]
    if mode == 'day' and points:
        return [row for row in points if row[0][:10] == points[-1][0][:10]]
    return points


class DuskWindow:
    def __init__(self, get_quote, master):
        root = tk.Toplevel(master)
        self.root = root
        self.get_quote = get_quote
        self.cache = {}
        self.market = chart.ZHESHANG_CODE
        self.reference = None
        self.next_refresh = 0
        self.mode, self.live, self.status = 'day', set(), {}
        self.pending, self.results = set(), queue.Queue()
        self.draw_id = self.mini = None
        self.closed = False
        root.title('金价托盘 · 暮金')
        root.configure(bg=NAV)
        root.geometry('980x680')
        root.minsize(760, 590)
        if (BASE/'app.ico').exists():
            root.iconbitmap(str(BASE/'app.ico'))
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.bar = tk.Frame(root, bg=NAV)
        self.bar.pack(fill='x', padx=20, pady=12)
        mark=tk.Canvas(self.bar,width=38,height=32,bg=NAV,highlightthickness=0)
        mark.pack(side='left',padx=(0,8))
        for x,y in [(18,3),(10,14),(26,14)]:
            mark.create_polygon(x-6,y,x+5,y,x+8,y+8,x-9,y+8,fill=GOLD,outline='')
        self.label(self.bar, '浙商银行积存金', 16, INK, NAV).pack(side='left')
        for text, cmd in [('联网刷新', self.refresh), ('置顶迷你卡', self.toggle_mini),
                          ('导出 CSV', self.export), ('伦敦金参考', self.open_reference)]:
            self.button(self.bar, text, cmd, GOLD if cmd==self.refresh else NAV, NAV if cmd==self.refresh else MUTED).pack(side='right', padx=3)
        summary=tk.Frame(root,bg=NAV)
        summary.pack(fill='x',padx=26,pady=(5,17))
        left=tk.Frame(summary,bg=NAV)
        left.pack(side='left')
        self.caption=self.label(left,'',10,GOLD,NAV)
        self.caption.pack(anchor='w')
        price_row=tk.Frame(left,bg=NAV)
        price_row.pack(anchor='w')
        self.price=self.label(price_row,'',44,INK,NAV)
        self.price.configure(font=('Segoe UI Light',44))
        self.price.pack(side='left')
        self.label(price_row,'元 / 克',11,MUTED,NAV).pack(side='left',anchor='s',pady=12,padx=9)
        stats=tk.Frame(summary,bg=NAV)
        stats.pack(side='right',anchor='center')
        for column,title,attr in [(0,'区间涨跌','change'),(1,'区间高点','high'),(2,'区间低点','low')]:
            cell=tk.Frame(stats,bg=NAV)
            cell.grid(row=0,column=column,padx=15,sticky='nw')
            self.label(cell,title,10,MUTED,NAV).pack(anchor='w')
            value=self.label(cell,'—',16,INK,NAV)
            value.configure(font=('Segoe UI Semibold',16))
            value.pack(anchor='w')
            setattr(self,attr,value)
        self.date=self.label(left,'',10,MUTED,NAV)
        self.date.pack(anchor='w')
        self.main = tk.Frame(root,bg=PAPER)
        self.main.pack(fill='both',expand=True,padx=14,pady=(0,14))
        head = tk.Frame(self.main,bg=PAPER)
        head.pack(fill='x',padx=20,pady=(20,0))
        self.label(head,'价格走势',16,INK,PAPER).pack(side='left')
        self.tabs = {}
        for mode, title in PERIODS.items():
            self.tabs[mode] = self.button(head,title,lambda m=mode:self.select(m),PAPER,INK)
        for b in reversed(list(self.tabs.values())):
            b.pack(side='right',padx=2)
        self.plot = tk.Canvas(self.main,bg=PAPER,highlightthickness=0)
        self.plot.pack(fill='both',expand=True,padx=14,pady=8)
        self.plot.bind('<Configure>',self.schedule_draw)
        self.plot.bind('<Motion>',self.inspect)
        self.plot.bind('<Leave>',lambda e:self.plot.delete('cursor'))
        self.foot = self.label(self.main,'',10,MUTED,PAPER)
        self.foot.pack(side='bottom',before=self.plot,anchor='w',padx=20,pady=(0,10))
        self.select('day')
        self.timer = root.after(150,self.poll)

    def label(self,parent,text,size,fg,bg):
        return tk.Label(parent,text=text,font=('Microsoft YaHei UI',size),fg=fg,bg=bg,
                        anchor='w',justify='left',bd=0)

    def button(self,parent,text,cmd,bg,fg):
        return tk.Button(parent,text=text,command=cmd,bg=bg,fg=fg,relief='flat',bd=0,highlightthickness=0,
                         font=('Microsoft YaHei UI',10),padx=8,pady=3,cursor='hand2',
                         activebackground=GOLD,activeforeground=NAV)

    def select(self,mode):
        self.mode=mode
        self.key='day' if mode=='day' else 'month'
        self.rows=series(self.cache.get(self.key,[]),mode)
        for m,b in self.tabs.items():
            b.configure(bg='#483d37' if mode==m else PAPER,fg=GOLD if mode==m else MUTED)
        self.caption.configure(text='最近报价' if self.key in self.live else '等待报价')
        self.price.configure(text='—')
        self.change.configure(text='')
        self.date.configure(text='')
        self.high.configure(text='—')
        self.low.configure(text='—')
        if self.rows:
            prices=[p for _,p in self.rows]
            a,b=prices[0],prices[-1]
            self.price.configure(text=f'{b:.2f}')
            self.change.configure(text=f'{b-a:+.2f}  ({(b-a)/a:+.2%})',fg=UP if b>a else DOWN if b<a else INK)
            self.date.configure(text=self.rows[-1][0])
            self.high.configure(text=f'{max(prices):.2f}')
            self.low.configure(text=f'{min(prices):.2f}')
        self.foot.configure(text=self.status.get(self.key,'正在获取浙商行情…'))
        self.schedule_draw()
        self.update_mini()
        if self.key not in self.cache and self.key not in self.status:
            self.refresh()

    def schedule_draw(self,event=None):
        if self.draw_id is None:
            self.draw_id=self.root.after_idle(self.draw)

    def draw(self):
        self.draw_id=None
        cv=self.plot
        cv.delete('all')
        self.coords=[]
        w,h=cv.winfo_width(),cv.winfo_height()
        if not self.rows or w<120 or h<100:
            cv.create_text(w/2,h/2,text='暂无可绘制的数据',fill=MUTED)
            return
        prices=[p for _,p in self.rows]
        lo,hi=min(prices),max(prices)
        pad=max((hi-lo)*.12,.02)
        bottom,top,x0,x1=h-55,26,82,w-87
        for i in range(5):
            y=top+(bottom-top)*i/4
            cv.create_line(x0,y,x1,y,fill=GRID)
            cv.create_text(x0-5,y,text=f'{hi+pad-(hi-lo+2*pad)*i/4:.2f}',anchor='e',fill=MUTED)
        self.coords=[(x0+(x1-x0)*i/max(1,len(prices)-1),
                      bottom-(bottom-top)*(p-lo+pad)/(hi-lo+2*pad)) for i,p in enumerate(prices)]
        color=UP if prices[-1]>prices[0] else DOWN if prices[-1]<prices[0] else MUTED
        if len(prices)>1:
            cv.create_polygon([(x0,bottom),*self.coords,(x1,bottom)],fill='#382c36' if color==UP else '#243733',outline='')
            cv.tag_lower(cv.find_all()[-1])
            cv.create_line(self.coords,fill=color,width=2)
        x,y=self.coords[-1]
        cv.create_line(x0,y,x1+4,y,dash=(2,6),fill='#766878')
        cv.create_oval(x-4,y-4,x+4,y+4,fill=color,outline=PAPER)
        cv.create_rectangle(x1+5,y-10,x1+82,y+12,fill=color,outline='')
        cv.create_text(x1+43,y,text=f'{prices[-1]:.2f}',fill=NAV,font=('Segoe UI Semibold',10))
        for i in sorted({round(j*(len(prices)-1)/3) for j in range(4)}):
            stamp=self.rows[i][0]
            cv.create_text(self.coords[i][0],bottom+14,text=stamp[11:16] if self.mode=='day' else stamp[5:],fill=MUTED)
        cv.create_text(x0,h-8,text='区间位置',anchor='w',fill=MUTED)
        x0+=65
        cv.create_line(x0,h-9,x1,h-9,fill=GRID,width=3)
        pos=(prices[-1]-lo)/(hi-lo) if hi>lo else .5
        x=x0+pos*(x1-x0)
        cv.create_oval(x-4,h-13,x+4,h-5,fill=GOLD,outline=GOLD)

    def inspect(self,event):
        cv=self.plot
        cv.delete('cursor')
        if not getattr(self,'coords',None): return
        coords=self.coords
        i=max(0,min(len(coords)-1,round((event.x-coords[0][0])*(len(coords)-1)/max(1,coords[-1][0]-coords[0][0]))))
        x,y=coords[i]
        stamp,p=self.rows[i]
        cv.create_line(x,20,x,cv.winfo_height()-47,dash=(3,4),fill=MUTED,tags='cursor')
        cv.create_text(min(max(x,91),cv.winfo_width()-91),10,text=f'{stamp}   {p:.2f}',fill=INK,tags='cursor')

    def refresh(self):
        key=self.key
        if key in self.pending: return
        self.next_refresh=time.monotonic()+30
        self.pending.add(key)
        self.status[key]='正在获取京东浙商行情…'
        self.foot.configure(text=self.status[key])
        def work():
            try:
                rows=chart.fetch_zheshang_history(key)
                if key=="day" and rows:
                    quote=self.get_quote() or {}
                    stamp=f"{quote.get('date','')} {quote.get('time','')}"
                    if (quote.get("code")==self.market and not quote.get("stale") and
                            stamp[:10]==rows[-1][0][:10] and stamp>rows[-1][0] and quote.get("price",0)>0):
                        rows.append((stamp,quote["price"]))
                if not rows: raise ValueError('暂无数据')
                self.results.put((key,rows))
            except Exception:
                self.results.put((key,None))
        threading.Thread(target=work,daemon=True).start()

    def poll(self):
        while not self.results.empty():
            key,rows=self.results.get_nowait()
            self.pending.discard(key)
            if rows:
                self.cache[key]=rows
                self.live.add(key)
                self.status[key]='京东浙商产品报价 · 数据截至 '+rows[-1][0]
            else:
                self.status[key]='刷新失败 · 显示上次报价' if key in self.cache else '行情获取失败 · 可点击联网刷新重试'
            if key==self.key:self.select(self.mode)
        if time.monotonic()>=self.next_refresh:
            self.refresh()
        self.timer=self.root.after(250,self.poll)

    def open_reference(self):
        if self.reference and self.reference.root.winfo_exists():
            self.reference.root.deiconify()
            self.reference.root.lift()
            return
        self.reference=chart.ChartWindow(self.get_quote, master=self.root, market="hf_XAU")

    def toggle_mini(self):
        if self.mini:
            self.mini.destroy()
            self.mini=None
            return
        self.mini=tk.Toplevel(self.root)
        self.mini.title('浙商积存金 · 迷你卡')
        self.mini.attributes('-topmost',True)
        self.mini.configure(bg=NAV)
        self.mini.protocol('WM_DELETE_WINDOW',self.toggle_mini)
        self.mtext=self.label(self.mini,'',12,GOLD,NAV)
        self.mtext.pack(anchor='w',padx=18,pady=(12,0))
        self.mprice=self.label(self.mini,'',36,INK,NAV)
        self.mprice.pack(anchor='w',padx=18,pady=(0,12))
        self.update_mini()

    def update_mini(self):
        if self.mini:
            self.mtext.configure(text='浙商积存金 · '+self.caption.cget('text')+'\n'+self.date.cget('text'))
            self.mprice.configure(text=self.price.cget('text')+' 元/克')

    def export(self):
        if not self.rows:return
        path=filedialog.asksaveasfilename(parent=self.root,defaultextension='.csv',
              initialfile=f'浙商积存金_{PERIODS[self.mode]}_{self.rows[-1][0][:10]}.csv',
              filetypes=[('CSV 表格','*.csv')])
        if path:
            try:
                with open(path,'w',newline='',encoding='utf-8-sig') as out:
                    writer=csv.writer(out)
                    writer.writerow(['报价时间','浙商积存金（元/克）'])
                    writer.writerows(self.rows)
            except OSError as exc:messagebox.showerror('导出失败',str(exc),parent=self.root)

    def close(self):
        if self.reference and self.reference.root.winfo_exists():
            self.reference.close()
        self.root.after_cancel(self.timer)
        if self.draw_id is not None:self.root.after_cancel(self.draw_id)
        self.root.destroy()
