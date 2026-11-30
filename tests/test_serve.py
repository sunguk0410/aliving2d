"""serve.py: local static server (editor + player demos)."""
import http.client
import json
import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from serve import Handler, ThreadingHTTPServer  # noqa: E402


class ServeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        code, data, head = response.status, response.read(), response.msg
        conn.close()
        return code, data, head

    def test_static_files(self):
        code, _, head = self.request('GET', '/')
        self.assertEqual(code, 302)
        self.assertEqual(head['Location'], '/studio/')
        self.assertEqual(self.request('GET', '/viewer/index.html')[0], 200)
        self.assertEqual(self.request('GET', '/studio/index.html')[0], 200)
        code, data, _ = self.request('GET', '/api/v2/jobs')
        self.assertEqual(code, 200)
        self.assertIn('jobs', json.loads(data))
        self.assertEqual(self.request('GET', '/engine/engine.js')[0], 200)
        code, _, head = self.request('GET', '/lib/vendor/face_mesh/face_mesh_solution_simd_wasm_bin.wasm')
        self.assertEqual(code, 200)
        self.assertEqual(head['Content-Type'], 'application/wasm')
        self.assertEqual(head['X-Content-Type-Options'], 'nosniff')

    def test_job_options(self):
        import tempfile
        from unittest import mock
        import serve
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(serve, 'WORK', Path(tmp)):
            d = Path(tmp) / '1116-000000-abcd'
            d.mkdir()
            (d / 'status.json').write_text(json.dumps({'id': d.name, 'state': 'done', 'steps': {}}), encoding='utf-8')
            origin = {'Origin': f'http://127.0.0.1:{self.server.server_port}', 'Content-Type': 'application/json'}
            code, data, _ = self.request('POST', f'/api/v2/jobs/{d.name}/options', b'{"ears": false, "x": 1}', origin)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(data)['options'], {'ears': False})
            jobs = json.loads(self.request('GET', '/api/v2/jobs')[1])['jobs']
            self.assertEqual(jobs[0]['options'], {'ears': False})
            code, data, _ = self.request('POST', f'/api/v2/jobs/{d.name}/options', b'{"ears": null}', origin)
            self.assertEqual(json.loads(data)['options'], {})
            # the hair over the ears: the covered drawing on / off, null = automatic
            code, data, _ = self.request('POST', f'/api/v2/jobs/{d.name}/options', b'{"earCover": false}', origin)
            self.assertEqual(json.loads(data)['options'], {'earCover': False})
            code, data, _ = self.request('POST', f'/api/v2/jobs/{d.name}/options', b'{"earCover": "yes"}', origin)
            self.assertEqual(json.loads(data)['options'], {'earCover': False})
            code, data, _ = self.request('POST', f'/api/v2/jobs/{d.name}/options', b'{"earCover": null}', origin)
            self.assertEqual(json.loads(data)['options'], {})
            code, _, _ = self.request('POST', '/api/v2/jobs/nope-job/options', b'{}', origin)
            self.assertEqual(code, 404)

    def test_capsule_media(self):
        """The mate's pictures / voice sample: bucket <folder>/media/ then the backend's PATCH; undone if refused."""
        import tempfile
        from unittest import mock
        import serve
        C = serve.capsule()
        png = bytes([0x89]) + b'PNG\r\n\x1a\n' + b'\0' * 32
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(serve, 'WORK', Path(tmp)), \
                mock.patch.object(C, 'info', return_value={'ready': True, 'backend': {'ready': True}}), \
                mock.patch.object(C, '_conf', return_value={'url': 'https://x.supabase.co', 'key': 'k'}), \
                mock.patch.object(C, '_req') as req, mock.patch.object(C, '_api') as api, \
                mock.patch.object(C, 'remove', return_value=[]) as rm:
            d = Path(tmp) / '1116-000000-abcd'
            d.mkdir()
            (d / 'status.json').write_text(json.dumps({'id': d.name, 'state': 'done', 'steps': {}}), encoding='utf-8')
            origin = {'Origin': f'http://127.0.0.1:{self.server.server_port}'}
            url = f'/api/v2/jobs/{d.name}/capsule/media/illustration'
            # no mate yet: refused
            self.assertEqual(self.request('POST', url, png, origin)[0], 409)
            (d / 'capsule_target.json').write_text(json.dumps({'mateId': 7, 'mateName': '채린'}), encoding='utf-8')
            (d / 'capsule.json').write_text(json.dumps([{'name': 'chaerin', 'version': 3}]), encoding='utf-8')
            code, data, _ = self.request('POST', url, png, origin)
            self.assertEqual(code, 200, data)
            got = json.loads(data)['media']['illustration']
            self.assertRegex(got['path'], r'^chaerin/media/illustration-\d{8}-\d{6}\.png$')
            self.assertEqual(req.call_args.args[1], f'/storage/v1/object/live2d-model/{got["path"]}')
            self.assertEqual(req.call_args.args[4]['x-upsert'], 'false')
            # served with a long cache (a bare '31536000' came back as 'private, no-cache')
            self.assertEqual(req.call_args.args[4]['cache-control'], 'public, max-age=31536000, immutable')
            api.assert_called_with('PATCH', '/internal/content/mates/7/images', {'illustrationPath': got['path']})
            self.assertIn('illustration', json.loads((d / 'capsule_target.json').read_text(encoding='utf-8'))['media'])
            # the voice sample is not a media upload (it goes with its voice: /capsule/voice)
            req.reset_mock()
            code, _, _ = self.request('POST', f'/api/v2/jobs/{d.name}/capsule/media/voice', png, origin)
            self.assertEqual(code, 404)
            req.assert_not_called()
            # a file that is not a picture: not sent
            code, _, _ = self.request('POST', f'/api/v2/jobs/{d.name}/capsule/media/card', b'ID3' + b'\0' * 20, origin)
            self.assertEqual(code, 400)
            req.assert_not_called()
            # the backend refuses: the file is deleted again, nothing remembered
            api.side_effect = RuntimeError('백엔드 400: cardImagePath는 …')
            code, data, _ = self.request('POST', f'/api/v2/jobs/{d.name}/capsule/media/card', png, origin)
            self.assertEqual(code, 400)
            self.assertIn('올린 파일도 지웠습니다', json.loads(data)['error'])
            self.assertTrue(rm.called)
            self.assertNotIn('card', json.loads((d / 'capsule_target.json').read_text(encoding='utf-8'))['media'])
            # clear: the backend gets '' and the record goes
            api.side_effect = None
            code, data, _ = self.request('POST', url + '/clear', b'', origin)
            self.assertEqual(code, 200)
            api.assert_called_with('PATCH', '/internal/content/mates/7/images', {'illustrationPath': ''})
            self.assertEqual(json.loads(data)['media'], {})
            # other pages cannot post
            self.assertNotEqual(self.request('POST', url, png, {'Origin': 'http://evil.example'})[0], 200)

    def test_capsule_auto_images(self):
        """Illustration and card from the base illustration: made once, kept when put in by hand, again on force."""
        import tempfile
        from unittest import mock
        from PIL import Image
        import serve
        C = serve.capsule()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(C, '_conf', return_value={'url': 'https://x.supabase.co', 'key': 'k'}), \
                mock.patch.object(C, '_req') as req, mock.patch.object(C, '_api') as api, \
                mock.patch.object(C, 'remove', return_value=[]) as rm:
            d = Path(tmp)
            Image.new('RGB', (400, 600), (200, 180, 160)).save(d / 'base_2x.png')
            (d / 'head_box.json').write_text(json.dumps({'x0': 120, 'y0': 20, 'size': 160}), encoding='utf-8')
            (d / 'capsule_target.json').write_text(json.dumps({'mateId': 7, 'mateName': '채린'}), encoding='utf-8')
            (d / 'capsule.json').write_text(json.dumps([{'name': 'chaerin', 'version': 3}]), encoding='utf-8')

            imgs, src = C.auto_images(str(d))
            self.assertEqual(C.media_type(imgs['card']), 'webp')
            import io
            self.assertEqual(Image.open(io.BytesIO(imgs['card'])).size[0] * 4, Image.open(io.BytesIO(imgs['card'])).size[1] * 3)
            self.assertEqual(Image.open(io.BytesIO(imgs['illustration'])).size, (400, 600))

            self.assertEqual(serve.capsule_auto_images(C, d), ['illustration', 'card'])
            path, body = api.call_args.args[1], api.call_args.args[2]
            self.assertEqual(path, '/internal/content/mates/7/images')
            self.assertRegex(body['illustrationPath'], r'^chaerin/media/illustration-.*\.webp$')
            self.assertRegex(body['cardImagePath'], r'^chaerin/media/card-.*\.webp$')
            self.assertEqual(req.call_count, 2)
            # the same base illustration: nothing sent again
            self.assertEqual(serve.capsule_auto_images(C, d), [])
            # a card put in by hand stays when the base illustration changes; the auto illustration is made again
            t = json.loads((d / 'capsule_target.json').read_text(encoding='utf-8'))
            t['media']['card'] = {'kind': 'card', 'path': 'chaerin/media/card-hand.png', 'url': 'u'}
            (d / 'capsule_target.json').write_text(json.dumps(t), encoding='utf-8')
            Image.new('RGB', (400, 600), (10, 20, 30)).save(d / 'base_2x.png')
            self.assertEqual(serve.capsule_auto_images(C, d), ['illustration'])
            self.assertEqual(serve.capsule_auto_images(C, d, force=True), ['illustration', 'card'])
            # the backend refuses: both files deleted, the record unchanged
            before = (d / 'capsule_target.json').read_text(encoding='utf-8')
            api.side_effect = RuntimeError('백엔드 400')
            with self.assertRaises(RuntimeError):
                serve.capsule_auto_images(C, d, force=True)
            self.assertEqual(len(rm.call_args.args[0]), 2)
            self.assertEqual((d / 'capsule_target.json').read_text(encoding='utf-8'), before)

    def test_capsule_voice(self):
        """The mate's voice: hear a sample, then that very sample goes up with its values in one PUT."""
        import tempfile
        from unittest import mock
        import serve
        C = serve.capsule()
        mp3 = b'ID3' + b'\0' * 40
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(serve, 'WORK', Path(tmp)), \
                mock.patch.object(C, 'info', return_value={'ready': True, 'backend': {'ready': True}}), \
                mock.patch.object(C, '_conf', return_value={'url': 'https://x.supabase.co', 'key': 'k'}), \
                mock.patch.object(C, 'speak', return_value=mp3) as speak, mock.patch.object(C, '_req') as req, \
                mock.patch.object(C, '_api') as api, mock.patch.object(C, 'remove', return_value=[]) as rm:
            d = Path(tmp) / '1116-000000-abcd'
            d.mkdir()
            (d / 'status.json').write_text(json.dumps({'id': d.name, 'state': 'done', 'steps': {}}), encoding='utf-8')
            (d / 'capsule_target.json').write_text(json.dumps({'mateId': 7, 'mateName': '채린'}), encoding='utf-8')
            (d / 'capsule.json').write_text(json.dumps([{'name': 'chaerin', 'version': 3}]), encoding='utf-8')
            origin = {'Origin': f'http://127.0.0.1:{self.server.server_port}', 'Content-Type': 'application/json'}
            base = f'/api/v2/jobs/{d.name}/capsule/voice'
            v = {'voice': 'nova', 'model': 'gpt-4o-mini-tts', 'instructions': '다정하게  말한다.', 'text': '안녕, 나 채린.'}
            # not heard yet: refused
            self.assertEqual(self.request('POST', base, json.dumps(v).encode(), origin)[0], 409)
            code, data, head = self.request('POST', base + '/preview', json.dumps(v).encode(), origin)
            self.assertEqual(code, 200)
            self.assertEqual(head['Content-Type'], 'audio/mpeg')
            self.assertEqual(data, mp3)
            self.assertEqual(speak.call_args.args[0]['instructions'], '다정하게 말한다.')
            # changed after hearing: refused
            other = dict(v, voice='coral')
            self.assertEqual(self.request('POST', base, json.dumps(other).encode(), origin)[0], 409)
            code, data, _ = self.request('POST', base, json.dumps(v).encode(), origin)
            self.assertEqual(code, 200, data)
            got = json.loads(data)['voice']
            self.assertRegex(got['path'], r'^chaerin/media/voice-\d{8}-\d{6}\.mp3$')
            self.assertEqual(req.call_args.args[3], 'audio/mpeg')
            api.assert_called_with('PUT', '/internal/content/mates/7/voice',
                                   {'voice': 'nova', 'model': 'gpt-4o-mini-tts', 'instructions': '다정하게 말한다.',
                                    'samplePath': got['path']})
            # tts-1 takes no instructions: none sent, none stored
            t1 = dict(v, model='tts-1')
            self.request('POST', base + '/preview', json.dumps(t1).encode(), origin)
            self.assertEqual(speak.call_args.args[0]['instructions'], '')
            # the backend refuses: the uploaded sample is deleted, the old voice stays
            api.side_effect = RuntimeError('백엔드 400')
            code, data, _ = self.request('POST', base, json.dumps(t1).encode(), origin)
            self.assertEqual(code, 400)
            self.assertTrue(rm.called)
            self.assertEqual(json.loads((d / 'capsule_target.json').read_text(encoding='utf-8'))['voice']['voice'], 'nova')
            # bad values
            api.side_effect = None
            bad = dict(v, voice='robot')
            self.assertEqual(self.request('POST', base + '/preview', json.dumps(bad).encode(), origin)[0], 400)
            # clear: PUT with nothing (the backend's defaults)
            code, data, _ = self.request('POST', base + '/clear', b'{}', origin)
            self.assertEqual(code, 200)
            api.assert_called_with('PUT', '/internal/content/mates/7/voice',
                                   {'voice': None, 'model': None, 'instructions': None, 'samplePath': None})
            self.assertIsNone(json.loads(data)['voice'])
            # ElevenLabs (ADR 0045 · 0046): the model picks it, voice = a voice ID, no instructions
            api.reset_mock()
            e = {'voice': 'AbC123xyz_-Q', 'model': 'eleven_v4_turbo', 'instructions': '무시됨', 'text': '[whispers] 쉿.',
                 'voiceName': '  한국   여성 '}
            code, data, _ = self.request('POST', base + '/preview', json.dumps(e).encode(), origin)
            self.assertEqual(code, 200, data)
            self.assertEqual(speak.call_args.args[0],
                             {'voice': 'AbC123xyz_-Q', 'model': 'eleven_v4_turbo', 'instructions': '', 'text': '[whispers] 쉿.'})
            code, data, _ = self.request('POST', base, json.dumps(e).encode(), origin)
            self.assertEqual(code, 200, data)
            got = json.loads(data)['voice']
            self.assertEqual(got['voiceName'], '한국 여성')
            api.assert_called_with('PUT', '/internal/content/mates/7/voice',
                                   {'voice': 'AbC123xyz_-Q', 'model': 'eleven_v4_turbo', 'instructions': None,
                                    'samplePath': got['path']})
            for bad in (dict(e, voice='한글'), dict(e, model='eleven_unknown'), dict(e, voice='coral', model='eleven_x')):
                self.assertEqual(self.request('POST', base + '/preview', json.dumps(bad).encode(), origin)[0], 400)

    def test_eleven_speak(self):
        """ElevenLabs request = the backend's ElevenLabsTtsClient (stream path aside): voice in the path, its settings."""
        import io
        from unittest import mock
        import serve
        C = serve.capsule()
        sent = {}

        def fake(req, timeout=0):
            sent['url'], sent['body'], sent['key'] = req.full_url, json.loads(req.data), req.get_header('Xi-api-key')
            return io.BytesIO(b'ID3')

        with mock.patch.dict('os.environ', {'ELEVENLABS_API_KEY': 'sk_test'}), \
                mock.patch.object(C.urllib.request, 'urlopen', side_effect=lambda r, timeout=0: mock.MagicMock(
                    __enter__=lambda s: fake(r), __exit__=lambda *a: False)):
            p = C.voice_params('VID1', 'eleven_v3', 'x', '안녕')
            self.assertEqual(C.speak(p), b'ID3')
        self.assertEqual(sent['url'], 'https://api.elevenlabs.io/v1/text-to-speech/VID1?output_format=mp3_44100_128')
        self.assertEqual(sent['key'], 'sk_test')
        self.assertEqual(sent['body']['model_id'], 'eleven_v3')
        self.assertEqual(sent['body']['voice_settings']['similarity_boost'], 0.75)
        self.assertNotIn('instructions', sent['body'])

    def test_job_extras_option(self):
        import tempfile
        from unittest import mock
        import serve
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(serve, 'WORK', Path(tmp)):
            d = Path(tmp) / '1116-000000-abcd'
            d.mkdir()
            (d / 'status.json').write_text(json.dumps({'id': d.name, 'state': 'done', 'steps': {}}), encoding='utf-8')
            origin = {'Origin': f'http://127.0.0.1:{self.server.server_port}', 'Content-Type': 'application/json'}
            code, data, _ = self.request('POST', f'/api/v2/jobs/{d.name}/options', b'{"extras": ["arms", "nope", "fx"]}', origin)
            self.assertEqual(json.loads(data)['options'], {'extras': ['arms', 'fx']})
            code, data, _ = self.request('POST', f'/api/v2/jobs/{d.name}/options', '{"name": "  은발  정장 "}'.encode(), origin)
            self.assertEqual(json.loads(data)['options']['name'], '은발 정장')
            jobs = json.loads(self.request('GET', '/api/v2/jobs')[1])['jobs']
            self.assertEqual(jobs[0]['name'], '은발 정장')

    def test_save_expression(self):
        import tempfile
        from unittest import mock
        import serve
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(serve, 'ROOT', tmp):
            b = Path(tmp) / 'bundles' / 'm1'
            b.mkdir(parents=True)
            (b / 'model.json').write_text(json.dumps({'params': [{'id': 'eyeSmile'}], 'expressions': []}), encoding='utf-8')
            origin = {'Origin': f'http://127.0.0.1:{self.server.server_port}', 'Content-Type': 'application/json'}
            body = json.dumps({'name': 'smile', 'label': '웃음', 'params': {'eyeSmile': 0.8, 'other': 1},
                               'model': '../bundles/m1/model.json'}).encode()
            code, data, _ = self.request('POST', '/api/v2/expressions', body, origin)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(data)['expressions']['smile']['params'], {'eyeSmile': 0.8, 'other': 1.0})
            m = json.loads((b / 'model.json').read_text(encoding='utf-8'))
            self.assertEqual(m['expressions'][0]['params'], {'eyeSmile': 0.8})
            self.assertTrue((b / 'expressions' / 'smile.exp3.json').is_file())
            code, _, _ = self.request('POST', '/api/v2/expressions', b'{"name": "../x", "params": {"a": 1}}', origin)
            self.assertEqual(code, 400)
            code, _, _ = self.request('POST', '/api/v2/expressions', json.dumps(
                {'name': 'smile', 'delete': True, 'model': '../bundles/m1/model.json'}).encode(), origin)
            m = json.loads((b / 'model.json').read_text(encoding='utf-8'))
            self.assertEqual(m['expressions'], [])

    def test_hidden_files_are_not_served(self):
        for path in ('/.git/config', '/serve.py', '/.gitignore', '/seethrough/server.py',
                     '/%2Egit/config', '/serve%2Epy', '/%2Egitignore', '/SERVE.PY'):
            self.assertEqual(self.request('GET', path)[0], 404, path)
            self.assertEqual(self.request('HEAD', path)[0], 404, path)

    def test_local_same_origin_only(self):
        self.assertEqual(self.request('GET', '/', headers={'Host': 'attacker.example'})[0], 403)
        self.assertEqual(self.request('GET', '/', headers={'Origin': 'https://example.com'})[0], 403)

    def test_read_only(self):
        for method in ('POST', 'PUT', 'DELETE'):
            self.assertEqual(self.request(method, '/index.html', b'x')[0], 405, method)

    def test_garbage_does_not_kill_the_server(self):
        with socket.create_connection(('127.0.0.1', self.server.server_port), timeout=3) as sock:
            sock.sendall(b'\x16\x03\x01 garbage\r\n\r\n')
            data = b''
            while len(data) < 65536:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
            self.assertIn(b'400', data)
        self.assertEqual(self.request('GET', '/viewer/index.html')[0], 200, 'server still healthy')


if __name__ == '__main__':
    unittest.main()
