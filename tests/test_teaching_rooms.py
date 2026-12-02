import json
import secrets
import unittest
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from sqlalchemy import select
import test_v21 as fixtures

app=fixtures.app

class TeachingRoomTests(unittest.TestCase):
    def setUp(self):
        fixtures.V21Tests.setUp(self)
        self.client=TestClient(app.app);self.tokens={};self.csrf={}
        with app.SessionLocal() as db:
            third=app.User(email='third@example.com',username='third',password_hash='unused',timezone='UTC');db.add(third);db.commit();self.third=third
            for person in (self.user,self.other,self.third):
                raw=secrets.token_urlsafe(24);self.tokens[person.id]=raw;self.csrf[person.id]='csrf-'+str(person.id)
                db.add(app.AuthSession(user_id=person.id,token_hash=app.token_hash(raw),expires_at=datetime.utcnow()+timedelta(days=1)))
            db.commit()
    def tearDown(self):self.client.close()
    def headers(self,user):return {'cookie':'sf_session='+self.tokens[user.id]+'; sf_csrf='+self.csrf[user.id],'X-CSRF-Token':self.csrf[user.id]}
    def create(self):
        result=self.client.post('/api/rooms',json={'title':'Информатика'},headers=self.headers(self.user));self.assertEqual(result.status_code,200,result.text);return result.json()
    def join(self,room,user=None):return self.client.post('/api/rooms/'+room['id']+'/join',json={'invite':room['invite']},headers=self.headers(user or self.other))
    def stroke(self,x=100):return {'kind':'stroke','tool':'pen','width':4,'color':'#111111','points':[[x,100],[x+40,140]]}
    def op(self,ident,value,version=0):return {'action':'upsert','id':ident,'version':version,'value':value}
    def batch(self,*ops):return {'type':'ops','batch_id':secrets.token_hex(10),'ops':list(ops)}
    def apply(self,room,user,message):
        with app.SessionLocal() as db:
            record=db.get(app.TeachingRoom,room['id']);person=db.get(app.User,user.id)
            return app.teaching_apply_batch(db,record,person,message)
    def receive(self,ws,kind):
        for _ in range(20):
            event=ws.receive_json()
            if event['type']=='error':self.fail(event['detail'])
            if event['type']==kind:return event
        self.fail('No '+kind+' message')
    def ws_headers(self,user):return {'origin':'http://testserver','cookie':self.headers(user)['cookie']}

    def test_invite_requires_auth_membership_and_does_not_grant_teacher_role(self):
        room=self.create();rid=room['id']
        self.assertEqual(self.client.get('/api/rooms/'+rid,headers=self.headers(self.other)).status_code,404)
        self.assertEqual(self.client.post('/api/rooms/'+rid+'/join',json={'invite':'wrong'},headers=self.headers(self.other)).status_code,403)
        response=self.join(room);self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.json()['role'],'student')
        self.assertEqual(self.client.put('/api/rooms/'+rid+'/settings',json={'presenting':True},headers=self.headers(self.other)).status_code,403)
        self.assertEqual(self.join(room,self.third).status_code,409)
        self.assertEqual(self.client.get('/api/rooms/'+rid).status_code,401)
        with app.SessionLocal() as db:self.assertNotIn(room['invite'],db.get(app.TeachingRoom,rid).invite_hash)

    def test_parallel_additions_are_preserved_and_teacher_can_correct_student(self):
        room=self.create();self.join(room)
        self.apply(room,self.user,self.batch(self.op('teacher',self.stroke())))
        self.apply(room,self.other,self.batch(self.op('student',self.stroke(300))))
        event=self.apply(room,self.user,self.batch(self.op('student',self.stroke(500),1)))
        self.assertEqual(event['ops'][0]['author'],self.other.id)
        data=self.client.get('/api/rooms/'+room['id'],headers=self.headers(self.other)).json()['document']['objects']
        self.assertEqual(set(data),{'teacher','student'});self.assertEqual(data['student']['value']['points'][0][0],500)

    def test_student_cannot_modify_or_remove_teacher_objects(self):
        from fastapi import HTTPException
        room=self.create();self.join(room);self.apply(room,self.user,self.batch(self.op('teacher',self.stroke())))
        for op in (self.op('teacher',self.stroke(400),1),{'action':'remove','id':'teacher','version':1}):
            with self.assertRaises(HTTPException) as error:self.apply(room,self.other,self.batch(op))
            self.assertEqual(error.exception.status_code,403)

    def test_object_conflict_is_atomic_and_replayed_batch_is_idempotent(self):
        from fastapi import HTTPException
        room=self.create();message=self.batch(self.op('one',self.stroke()));first=self.apply(room,self.user,message);second=self.apply(room,self.user,message)
        self.assertEqual(first,second)
        with self.assertRaises(HTTPException) as error:self.apply(room,self.user,self.batch(self.op('new',self.stroke()),self.op('one',self.stroke(300),0)))
        self.assertEqual(error.exception.status_code,409)
        snapshot=self.client.get('/api/rooms/'+room['id'],headers=self.headers(self.user)).json();self.assertEqual(snapshot['room']['revision'],1);self.assertNotIn('new',snapshot['document']['objects'])

    def test_delete_tombstone_preserves_author_and_version_for_undo(self):
        room=self.create();self.join(room);self.apply(room,self.other,self.batch(self.op('student',self.stroke())))
        self.apply(room,self.user,self.batch({'action':'remove','id':'student','version':1}))
        event=self.apply(room,self.user,self.batch(self.op('student',self.stroke(),2)))
        self.assertEqual(event['ops'][0]['author'],self.other.id);self.assertEqual(event['ops'][0]['version'],3)

    def test_readonly_and_closed_rooms_reject_mutations(self):
        from fastapi import HTTPException
        room=self.create();self.join(room);rid=room['id']
        self.assertEqual(self.client.put('/api/rooms/'+rid+'/settings',json={'student_write':False},headers=self.headers(self.user)).status_code,200)
        with self.assertRaises(HTTPException):self.apply(room,self.other,self.batch(self.op('x',self.stroke())))
        self.assertEqual(self.client.put('/api/rooms/'+rid+'/settings',json={'closed':True},headers=self.headers(self.user)).status_code,200)
        with self.assertRaises(HTTPException):self.apply(room,self.user,self.batch(self.op('x',self.stroke())))

    def test_images_are_shared_only_with_room_members(self):
        room=self.create();rid=room['id'];self.join(room)
        # A tiny valid PNG, never a user-uploaded file.
        import base64
        raw=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6v9sAAAAASUVORK5CYII=')
        response=self.client.post('/api/rooms/'+rid+'/images',files={'file':('a.png',raw,'image/png')},headers=self.headers(self.other));self.assertEqual(response.status_code,200,response.text)
        name=response.json()['stored_name'];url='/api/rooms/'+rid+'/images/'+name
        self.assertEqual(self.client.get(url,headers=self.headers(self.user)).status_code,200)
        self.assertEqual(self.client.get(url,headers=self.headers(self.third)).status_code,404)
        different=self.create();self.assertEqual(self.client.get('/api/rooms/'+different['id']+'/images/'+name,headers=self.headers(self.user)).status_code,404)

    def test_websocket_broadcasts_persisted_strokes_and_teacher_view(self):
        room=self.create();self.join(room);rid=room['id']
        with TestClient(app.app) as client:
            with client.websocket_connect('/ws/rooms/'+rid,headers=self.ws_headers(self.user)) as teacher:
                teacher.send_json({'type':'hello','csrf':self.csrf[self.user.id]});self.receive(teacher,'snapshot')
                with client.websocket_connect('/ws/rooms/'+rid,headers=self.ws_headers(self.other)) as student:
                    student.send_json({'type':'hello','csrf':self.csrf[self.other.id]});self.receive(student,'snapshot')
                    student.send_json(self.batch(self.op('student_live',self.stroke())))
                    event=self.receive(teacher,'ops');self.assertEqual(event['ops'][0]['author'],self.other.id)
                    client.put('/api/rooms/'+rid+'/settings',json={'presenting':True},headers=self.headers(self.user))
                    teacher.send_json({'type':'presence','cursor':{'x':200,'y':300,'tool':'pen'},'view':{'x':900,'y':600,'scale':2}})
                    event=self.receive(student,'presence');self.assertEqual(event['view']['scale'],2);self.assertEqual(event['cursor']['x'],200)
        data=self.client.get('/api/rooms/'+rid,headers=self.headers(self.user)).json();self.assertIn('student_live',data['document']['objects'])

    def test_websocket_rejects_foreign_origin_and_wrong_csrf(self):
        room=self.create();rid=room['id']
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect('/ws/rooms/'+rid,headers={**self.ws_headers(self.user),'origin':'https://attacker.example'}):pass
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect('/ws/rooms/'+rid,headers=self.ws_headers(self.user)) as ws:
                ws.send_json({'type':'hello','csrf':'wrong'});ws.receive_json()

    def test_removed_student_loses_api_access_and_old_invite_is_invalid(self):
        room=self.create();rid=room['id'];self.join(room)
        self.assertEqual(self.client.delete('/api/rooms/'+rid+'/members/'+str(self.other.id),headers=self.headers(self.user)).status_code,200)
        self.assertEqual(self.client.get('/api/rooms/'+rid,headers=self.headers(self.other)).status_code,404)
        self.assertEqual(self.join(room).status_code,403)

    def test_dedicated_board_routes_serve_the_application(self):
        self.assertEqual(self.client.get('/board').status_code,200)
        self.assertEqual(self.client.get('/board/'+self.create()['id']).status_code,200)
