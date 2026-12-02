"""Authenticated, operation-based tutoring boards. One application worker is required."""
import asyncio
from contextlib import suppress
import hashlib
import hmac
import json
import math
import re
import secrets
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse
from fastapi import Depends, HTTPException, UploadFile, File, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from sqlalchemy import select, ForeignKey, String, Text, Integer, Boolean, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

OBJECT_ID=re.compile(r'^[A-Za-z0-9_-]{1,80}$')
TOOLS={'pen','marker','line','rectangle','ellipse','triangle','parallelogram','arrow','cylinder','box','cone','sphere','pyramid'}
def finite(value):return type(value) in (int,float) and math.isfinite(value)
def digest(value):return hashlib.sha256(value.encode()).hexdigest()

def validate_value(value):
    if not isinstance(value,dict):raise HTTPException(422,'Некорректный объект')
    kind=value.get('kind')
    if kind=='stroke':
        points=value.get('points');width=value.get('width');color=value.get('color')
        if value.get('tool') not in TOOLS or not finite(width) or not 1<=width<=40 or not isinstance(color,str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',color):raise HTTPException(422,'Некорректный штрих')
        if not isinstance(points,list) or not 1<=len(points)<=4000 or any(not isinstance(p,list) or len(p)!=2 or not all(finite(n) for n in p) or not 0<=p[0]<=12000 or not 0<=p[1]<=8000 for p in points):raise HTTPException(422,'Некорректные точки')
        return {'kind':kind,'tool':value['tool'],'width':width,'color':color,'points':points}
    if kind=='image':
        name=value.get('stored_name','');x,y,w,h=(value.get(k) for k in ('x','y','w','h'))
        if not isinstance(name,str) or not re.fullmatch(r'[a-f0-9]{32}\.(jpg|png|webp)',name) or not all(finite(n) for n in (x,y,w,h)) or not(0<=x<=11960 and 0<=y<=7960 and 40<=w<=12000 and 40<=h<=8000 and x+w<=12000.01 and y+h<=8000.01):raise HTTPException(422,'Некорректное фото')
        return {'kind':kind,'stored_name':name,'x':x,'y':y,'w':w,'h':h}
    raise HTTPException(422,'Неизвестный объект')

def install(c):
    Base=c['Base'];app=c['app'];Session=c['SessionLocal'];auth=c['current_user'];dbdep=c['dbdep'];User=c['User']
    class TeachingRoom(Base):
        __tablename__='teaching_rooms'
        id:Mapped[str]=mapped_column(String(32),primary_key=True)
        owner_id:Mapped[int]=mapped_column(ForeignKey('users.id',ondelete='CASCADE'),index=True)
        title:Mapped[str]=mapped_column(String(180))
        invite_hash:Mapped[str]=mapped_column(String(64))
        invite_until:Mapped[datetime]=mapped_column(DateTime)
        revision:Mapped[int]=mapped_column(Integer,default=0)
        document:Mapped[str]=mapped_column(Text,default='{"objects":{},"grid":true}')
        presenting:Mapped[bool]=mapped_column(Boolean,default=False)
        student_write:Mapped[bool]=mapped_column(Boolean,default=True)
        closed:Mapped[bool]=mapped_column(Boolean,default=False)
        created_at:Mapped[datetime]=mapped_column(DateTime,default=datetime.utcnow)
    class TeachingMember(Base):
        __tablename__='teaching_members'
        room_id:Mapped[str]=mapped_column(ForeignKey('teaching_rooms.id',ondelete='CASCADE'),primary_key=True)
        user_id:Mapped[int]=mapped_column(ForeignKey('users.id',ondelete='CASCADE'),primary_key=True)
    class TeachingBatch(Base):
        __tablename__='teaching_batches'
        room_id:Mapped[str]=mapped_column(ForeignKey('teaching_rooms.id',ondelete='CASCADE'),primary_key=True)
        id:Mapped[str]=mapped_column(String(80),primary_key=True)
        user_id:Mapped[int]=mapped_column(ForeignKey('users.id',ondelete='CASCADE'))
        result:Mapped[str]=mapped_column(Text)
    class TeachingAsset(Base):
        __tablename__='teaching_assets'
        room_id:Mapped[str]=mapped_column(ForeignKey('teaching_rooms.id',ondelete='CASCADE'),primary_key=True)
        stored_name:Mapped[str]=mapped_column(String(40),primary_key=True)
        user_id:Mapped[int]=mapped_column(ForeignKey('users.id',ondelete='CASCADE'))
    Base.metadata.create_all(c['engine'],tables=[TeachingRoom.__table__,TeachingMember.__table__,TeachingBatch.__table__,TeachingAsset.__table__])
    peers={};locks={}
    def room_lock(rid):return locks.setdefault(rid,asyncio.Lock())
    def member(db,rid,user):
        room=db.get(TeachingRoom,rid)
        if not room or not db.get(TeachingMember,(rid,user.id)):raise HTTPException(404,'Учебная комната не найдена или нет доступа')
        return room
    def teacher(room,user):
        if room.owner_id!=user.id:raise HTTPException(403,'Действие доступно преподавателю')
    def room_meta(db,room,user):
        members=[]
        for person in db.scalars(select(User).join(TeachingMember,TeachingMember.user_id==User.id).where(TeachingMember.room_id==room.id)).all():
            members.append({'id':person.id,'name':person.display_name or person.username,'role':'teacher' if person.id==room.owner_id else 'student'})
        return {'id':room.id,'title':room.title,'role':'teacher' if room.owner_id==user.id else 'student','owner_id':room.owner_id,'revision':room.revision,'presenting':room.presenting,'student_write':room.student_write,'closed':room.closed,'members':members}
    def snapshot(db,room,user):return {'type':'snapshot','room':room_meta(db,room,user),'document':json.loads(room.document)}
    def socket_user(db,ws):
        raw=ws.cookies.get('sf_session','');session=db.scalar(select(c['AuthSession']).where(c['AuthSession'].token_hash==c['token_hash'](raw),c['AuthSession'].expires_at>datetime.utcnow())) if raw else None
        return db.get(User,session.user_id) if session else None
    async def enqueue(peer,message):
        try:peer['queue'].put_nowait(message)
        except asyncio.QueueFull:
            if message.get('type') not in ('presence','peers'):
                try:await peer['socket'].close(code=1013)
                except Exception:pass
    async def broadcast(rid,message,exclude=None):
        for peer_id,peer in list(peers.get(rid,{}).items()):
            if peer_id!=exclude:await enqueue(peer,message)
    async def presence_list(rid):
        await broadcast(rid,{'type':'peers','peers':[{'id':key,'user_id':value['user_id'],'name':value['name'],'role':value['role']} for key,value in peers.get(rid,{}).items()]})

    @app.get('/board')
    @app.get('/board/{rid}')
    def board_page(rid:str=''):
        return FileResponse(c['BASE']/'static/index.html',headers={'Cache-Control':'no-cache','Referrer-Policy':'no-referrer'})
    @app.get('/api/rooms')
    def rooms(user=Depends(auth),db=Depends(dbdep)):
        values=db.scalars(select(TeachingRoom).join(TeachingMember,TeachingMember.room_id==TeachingRoom.id).where(TeachingMember.user_id==user.id).order_by(TeachingRoom.created_at.desc())).all()
        return [room_meta(db,room,user) for room in values]
    @app.post('/api/rooms')
    def create_room(d:dict,user=Depends(auth),db=Depends(dbdep)):
        title=str(d.get('title','Занятие')).strip()
        if not 1<=len(title)<=180:raise HTTPException(422,'Укажи название занятия до 180 символов')
        if db.scalar(select(func.count()).select_from(TeachingRoom).where(TeachingRoom.owner_id==user.id))>=100:raise HTTPException(422,'Можно создать до 100 учебных комнат')
        rid=secrets.token_hex(12);token=secrets.token_urlsafe(32)
        room=TeachingRoom(id=rid,owner_id=user.id,title=title,invite_hash=digest(token),invite_until=datetime.utcnow()+timedelta(days=7));db.add(room);db.flush();db.add(TeachingMember(room_id=rid,user_id=user.id));db.commit()
        return {**room_meta(db,room,user),'invite':token}
    @app.get('/api/rooms/{rid}')
    def get_room(rid:str,user=Depends(auth),db=Depends(dbdep)):return snapshot(db,member(db,rid,user),user)
    @app.post('/api/rooms/{rid}/join')
    async def join_room(rid:str,d:dict,user=Depends(auth),db=Depends(dbdep)):
        async with room_lock(rid):
            room=db.get(TeachingRoom,rid)
            if not room:raise HTTPException(404,'Приглашение недействительно')
            if db.get(TeachingMember,(rid,user.id)):return room_meta(db,room,user)
            token=d.get('invite','')
            if room.closed or not isinstance(token,str) or len(token)>100 or room.invite_until<datetime.utcnow() or not hmac.compare_digest(room.invite_hash,digest(token)):raise HTTPException(403,'Приглашение истекло или недействительно')
            if db.scalar(select(func.count()).select_from(TeachingMember).where(TeachingMember.room_id==rid))>=2:raise HTTPException(409,'В этой комнате уже есть ученик. Создай отдельную комнату для другого занятия.')
            db.add(TeachingMember(room_id=rid,user_id=user.id));db.commit()
            await broadcast(rid,{'type':'membership'})
            return room_meta(db,room,user)
    @app.post('/api/rooms/{rid}/invite')
    def new_invite(rid:str,user=Depends(auth),db=Depends(dbdep)):
        room=member(db,rid,user);teacher(room,user);token=secrets.token_urlsafe(32);room.invite_hash=digest(token);room.invite_until=datetime.utcnow()+timedelta(days=7);db.commit();return {'invite':token}
    @app.delete('/api/rooms/{rid}/members/{uid}')
    async def remove_member(rid:str,uid:int,user=Depends(auth),db=Depends(dbdep)):
        async with room_lock(rid):
            room=member(db,rid,user);teacher(room,user)
            if uid==room.owner_id:raise HTTPException(422,'Нельзя удалить преподавателя')
            row=db.get(TeachingMember,(rid,uid))
            if row:db.delete(row);db.commit()
            # Revoking access also invalidates unused copies of the old invitation.
            room.invite_hash=digest(secrets.token_urlsafe(32));db.commit()
            for peer in list(peers.get(rid,{}).values()):
                if peer['user_id']==uid:
                    try:await peer['socket'].close(code=1008)
                    except Exception:pass
            await broadcast(rid,{'type':'membership'});return {'ok':True}
    @app.put('/api/rooms/{rid}/settings')
    async def settings(rid:str,d:dict,user=Depends(auth),db=Depends(dbdep)):
        async with room_lock(rid):
            room=member(db,rid,user);teacher(room,user)
            for name in ('presenting','student_write','closed'):
                if name in d:
                    if type(d[name]) is not bool:raise HTTPException(422,'Некорректный переключатель')
                    setattr(room,name,d[name])
            if room.closed:room.presenting=False
            db.commit();meta=room_meta(db,room,user)
            await broadcast(rid,{'type':'settings','presenting':room.presenting,'student_write':room.student_write,'closed':room.closed});return meta
    @app.post('/api/rooms/{rid}/images')
    async def upload(rid:str,file:UploadFile=File(...),user=Depends(auth),db=Depends(dbdep)):
        room=member(db,rid,user)
        if room.closed or (room.owner_id!=user.id and not room.student_write):raise HTTPException(403,'Сейчас доска доступна только для просмотра')
        if file.content_type not in ('image/jpeg','image/png','image/webp'):raise HTTPException(415,'Выбери JPG, PNG или WEBP')
        if db.scalar(select(func.count()).select_from(TeachingAsset).where(TeachingAsset.room_id==rid))>=200:raise HTTPException(413,'В комнате достигнут лимит фотографий')
        stored,mime,name=await c['store_image'](file)
        db.add(TeachingAsset(room_id=rid,stored_name=stored,user_id=user.id))
        try:db.commit()
        except Exception:db.rollback();(c['UPLOAD_DIR']/stored).unlink(missing_ok=True);raise
        return {'stored_name':stored}
    @app.get('/api/rooms/{rid}/images/{stored}')
    def room_image(rid:str,stored:str,user=Depends(auth),db=Depends(dbdep)):
        member(db,rid,user)
        if not re.fullmatch(r'[a-f0-9]{32}\.(jpg|png|webp)',stored) or not db.get(TeachingAsset,(rid,stored)) or not(c['UPLOAD_DIR']/stored).is_file():raise HTTPException(404,'Фото не найдено')
        return FileResponse(c['UPLOAD_DIR']/stored,headers={'Cache-Control':'private, no-store'})

    def apply_batch(db,room,user,message):
        batch_id=message.get('batch_id');ops=message.get('ops')
        if not isinstance(batch_id,str) or not OBJECT_ID.fullmatch(batch_id) or not isinstance(ops,list) or len(ops)>100 or not ops and 'grid' not in message:raise HTTPException(422,'Некорректная группа действий')
        prior=db.get(TeachingBatch,(room.id,batch_id))
        if prior:
            if prior.user_id!=user.id:raise HTTPException(409,'Номер операции занят')
            return json.loads(prior.result)
        if room.closed or user.id!=room.owner_id and not room.student_write:raise HTTPException(403,'Сейчас доска доступна только для просмотра')
        document=json.loads(room.document);objects=document['objects'];result=[];seen=set()
        if 'grid' in message:
            if user.id!=room.owner_id:raise HTTPException(403,'Клетку общей доски настраивает преподаватель')
            if type(message['grid']) is not bool:raise HTTPException(422,'Некорректная клетка')
            document['grid']=message['grid']
        for op in ops:
            if not isinstance(op,dict):raise HTTPException(422,'Некорректная операция')
            ident=op.get('id');version=op.get('version')
            if not isinstance(ident,str) or not OBJECT_ID.fullmatch(ident) or ident in seen or type(version) is not int or version<0:raise HTTPException(422,'Некорректный объект или его версия')
            seen.add(ident);old=objects.get(ident)
            if old and user.id!=room.owner_id and old['author']!=user.id:raise HTTPException(403,'Ученик может изменять только свои записи')
            if (old['version'] if old else 0)!=version:raise HTTPException(409,'Этот фрагмент изменён другим участником. Локальную копию можно скачать.')
            if op.get('action')=='remove':
                if not old:raise HTTPException(409,'Объект уже отсутствует')
                record={'id':ident,'version':version+1,'author':old['author'],'deleted':True,'value':None};objects[ident]=record
                result.append({'action':'remove',**record});continue
            if op.get('action')!='upsert':raise HTTPException(422,'Неизвестное действие')
            value=validate_value(op.get('value'))
            if value['kind']=='image' and not db.get(TeachingAsset,(room.id,value['stored_name'])):raise HTTPException(403,'Фото не принадлежит этой комнате')
            record={'id':ident,'version':version+1,'author':old['author'] if old else user.id,'value':value};objects[ident]=record;result.append({'action':'upsert',**record})
        active=[o for o in objects.values() if not o.get('deleted')]
        if len(active)>5000 or sum(len(o['value'].get('points',[])) for o in active)>200000 or sum(o['value']['kind']=='image' for o in active)>40:raise HTTPException(413,'Доска переполнена. Сохрани копию и начни следующую комнату.')
        encoded=json.dumps(document,separators=(',',':'),ensure_ascii=False)
        if len(encoded)>8000000:raise HTTPException(413,'Слишком большой документ')
        previous_revision=room.revision;event={'type':'ops','batch_id':batch_id,'revision':previous_revision+1,'ops':result,'user_id':user.id,'grid':document['grid']}
        count=db.query(TeachingRoom).filter(TeachingRoom.id==room.id,TeachingRoom.revision==previous_revision).update({'document':encoded,'revision':previous_revision+1},synchronize_session=False)
        if count!=1:db.rollback();raise HTTPException(409,'Доска изменилась. Подключись заново.')
        db.add(TeachingBatch(room_id=room.id,id=batch_id,user_id=user.id,result=json.dumps(event,separators=(',',':'))));db.commit();return event

    @app.websocket('/ws/rooms/{rid}')
    async def socket(ws:WebSocket,rid:str):
        origin=urlparse(ws.headers.get('origin',''))
        if origin.scheme not in ('http','https') or origin.netloc!=ws.headers.get('host',''):
            await ws.close(code=1008);return
        with Session() as db:
            user=socket_user(db,ws)
            if not user:
                await ws.close(code=1008);return
            try:member(db,rid,user)
            except HTTPException:await ws.close(code=1008);return
            uid=user.id;name=user.display_name or user.username
        await ws.accept();peer_id=secrets.token_hex(10);sender=None
        try:
            hello=await asyncio.wait_for(ws.receive_json(),timeout=8)
            csrf=ws.cookies.get('sf_csrf','')
            if not csrf or not isinstance(hello,dict) or not isinstance(hello.get('csrf'),str) or not hmac.compare_digest(csrf,hello['csrf']):await ws.close(code=1008);return
            async with room_lock(rid):
                with Session() as db:
                    user=db.get(User,uid);room=member(db,rid,user);initial=snapshot(db,room,user)
                peer={'socket':ws,'queue':asyncio.Queue(maxsize=64),'user_id':uid,'name':name,'role':initial['room']['role']};peers.setdefault(rid,{})[peer_id]=peer
                await ws.send_json({**initial,'peer_id':peer_id})
            async def send_queue():
                try:
                    while True:await asyncio.wait_for(ws.send_json(await peer['queue'].get()),timeout=5)
                except Exception:
                    try:await ws.close(code=1013)
                    except Exception:pass
            sender=asyncio.create_task(send_queue());await presence_list(rid);window=time.monotonic();messages=0
            while True:
                raw=await ws.receive_text()
                if len(raw.encode())>256000:await ws.close(code=1009);break
                now=time.monotonic()
                if now-window>=1:window=now;messages=0
                messages+=1
                if messages>45:await ws.close(code=1008);break
                try:
                    data=json.loads(raw)
                    if not isinstance(data,dict):raise HTTPException(422,'Некорректное сообщение')
                    with Session() as db:
                        user=socket_user(db,ws)
                        if not user:await ws.close(code=1008);break
                        room=member(db,rid,user)
                        if data.get('type')=='ping':await enqueue(peer,{'type':'pong'});continue
                        if data.get('type')=='sync':await enqueue(peer,snapshot(db,room,user));continue
                    if data.get('type')=='ops':
                        async with room_lock(rid):
                            with Session() as db:
                                user=db.get(User,uid);room=member(db,rid,user);event=apply_batch(db,room,user,data)
                            await broadcast(rid,event)
                    elif data.get('type')=='presence':
                        cursor=data.get('cursor');preview=data.get('preview');view=data.get('view')
                        event={'type':'presence','peer_id':peer_id,'user_id':uid,'name':name,'role':peer['role'],'cursor':None,'preview':None}
                        if isinstance(cursor,dict) and finite(cursor.get('x')) and finite(cursor.get('y')) and 0<=cursor['x']<=12000 and 0<=cursor['y']<=8000:event['cursor']={'x':cursor['x'],'y':cursor['y'],'tool':str(cursor.get('tool','pen'))[:20]}
                        if preview is not None and not room.closed and (uid==room.owner_id or room.student_write):event['preview']=validate_value({**preview,'kind':'stroke'})
                        if uid==room.owner_id and room.presenting and isinstance(view,dict) and all(finite(view.get(k)) for k in ('x','y','scale')) and 0<=view['x']<=12000 and 0<=view['y']<=8000 and .01<=view['scale']<=20:event['view']={k:view[k] for k in ('x','y','scale')}
                        await broadcast(rid,event,exclude=peer_id)
                    else:raise HTTPException(422,'Неизвестное сообщение')
                except (HTTPException,ValueError,TypeError) as error:
                    detail=error.detail if isinstance(error,HTTPException) else 'Некорректные данные'
                    await enqueue(peer,{'type':'error','batch_id':data.get('batch_id') if isinstance(locals().get('data'),dict) else None,'detail':detail,'code':error.status_code if isinstance(error,HTTPException) else 422})
        except (WebSocketDisconnect,asyncio.TimeoutError,RuntimeError,ValueError,TypeError):pass
        finally:
            if sender:
                sender.cancel()
                with suppress(asyncio.CancelledError):await sender
            peers.get(rid,{}).pop(peer_id,None)
            if not peers.get(rid):peers.pop(rid,None)
            else:await presence_list(rid)
    return {'TeachingRoom':TeachingRoom,'TeachingMember':TeachingMember,'TeachingBatch':TeachingBatch,'TeachingAsset':TeachingAsset,'teaching_apply_batch':apply_batch}
