"""In-memory fake of frequenteasy for tests and local trials. Dev only.

    app = create_app('some-key'); app.add_reward('r1', '2x1'); app.add_canje('1234', 'r1', 'Ana')

Switch `app.fail_mode` to None, '500', 'slow' (sleeps past the client timeout)
or 'down' (drops the connection without an answer).
"""
import itertools
import time
import uuid

from flask import Flask, jsonify, request

SLOW_SECONDS = 6  # just above the client's 4 s timeout
MAX_BAD_PINS = 10  # per key per minute


def create_app(api_key: str) -> Flask:
    app = Flask(__name__)
    app.fail_mode = None
    rewards, canjes, bad_pins = {}, {}, []
    counter = itertools.count(1)

    def err(status, code, message):
        return jsonify({'error': code, 'message': message}), status

    def add_reward(id, titulo, activa=True):
        rewards[id] = {'id': id, 'titulo': titulo, 'activa': activa}

    def remove_reward(id):
        rewards.pop(id, None)

    def add_canje(pin, reward_id, nombre, estado='pendiente'):
        cid = f'c{next(counter)}-{uuid.uuid4().hex[:6]}'
        canjes[cid] = {'id': cid, 'pin': pin, 'estado': estado, 'cliente': {'nombre': nombre},
                       'recompensa': {'id': reward_id, 'titulo': rewards[reward_id]['titulo']},
                       'venceEn': None, 'referenciaExterna': None}
        return cid

    def state(canje_id):
        return canjes[canje_id]['estado']

    app.add_reward, app.remove_reward, app.add_canje, app.state = add_reward, remove_reward, add_canje, state

    @app.before_request
    def gate():
        if app.fail_mode == '500':
            return err(500, 'ERROR_INTERNO', 'Error interno.')
        if app.fail_mode == 'down':
            try:
                request.environ['werkzeug.socket'].shutdown(2)
            except OSError:
                pass
            return '', 204
        if app.fail_mode == 'slow':
            time.sleep(SLOW_SECONDS)
        if request.headers.get('Authorization') != f'Bearer {api_key}':
            return err(401, 'NO_AUTORIZADO', 'Llave inválida.')

    @app.get('/recompensas')
    def list_rewards():
        return jsonify(list(rewards.values()))

    @app.get('/canjes/por-pin/<pin>')
    def by_pin(pin):
        now = time.time()
        bad_pins[:] = [t for t in bad_pins if now - t < 60]
        if len(bad_pins) >= MAX_BAD_PINS:
            return err(429, 'DEMASIADOS_INTENTOS', 'Demasiados intentos. Espera un minuto.')
        for c in canjes.values():
            if c['pin'] == pin:
                return jsonify(c)
        bad_pins.append(now)
        return err(404, 'PIN_NO_ENCONTRADO', 'PIN no encontrado.')

    def find(cid):
        return canjes.get(cid)

    @app.post('/canjes/<cid>/aplicar')
    def aplicar(cid):
        c = find(cid)
        if c is None:
            return err(404, 'CANJE_NO_ENCONTRADO', 'Canje no encontrado.')
        ref = (request.get_json(silent=True) or {}).get('referenciaExterna')
        if c['estado'] == 'aplicado':
            if c['referenciaExterna'] == ref:
                return jsonify(c)
            return err(409, 'YA_APLICADO', 'Este canje ya está aplicado a otra cuenta.')
        if c['estado'] != 'pendiente':
            return err(409, 'NO_PENDIENTE', 'Este canje ya no está pendiente.')
        c['estado'], c['referenciaExterna'] = 'aplicado', ref
        return jsonify(c)

    @app.post('/canjes/<cid>/liberar')
    def liberar(cid):
        c = find(cid)
        if c is None:
            return err(404, 'CANJE_NO_ENCONTRADO', 'Canje no encontrado.')
        if c['estado'] == 'consumido':
            return err(409, 'YA_CONSUMIDO', 'Este canje ya fue consumido.')
        if c['estado'] == 'aplicado':
            c['estado'], c['referenciaExterna'] = 'pendiente', None
        return jsonify(c)

    @app.post('/canjes/<cid>/consumir')
    def consumir(cid):
        c = find(cid)
        if c is None:
            return err(404, 'CANJE_NO_ENCONTRADO', 'Canje no encontrado.')
        if c['estado'] == 'pendiente':
            return err(409, 'NO_APLICADO', 'Este canje no está aplicado.')
        if c['estado'] == 'aplicado':
            c['estado'] = 'consumido'
        return jsonify(c)

    return app


DEMO_REWARDS = [('demo-cerveza', '1 cerveza gratis'),
                ('demo-billar', '30 minutos de billar gratis'),
                ('demo-cuenta', '10% de descuento en la cuenta')]
DEMO_PINS = [('111111', 'demo-cerveza', 'Ana'), ('222222', 'demo-billar', 'Luis'),
             ('333333', 'demo-cuenta', 'Marta'), ('444444', 'demo-cerveza', 'Pedro')]


def main(argv=None):
    """Run the fake with demo data: python -m app.dev.fake_frequenteasy --port 8099 --api-key KEY

    Trials only. Binds 127.0.0.1, so only processes in the same container reach it.
    """
    import argparse
    import logging
    ap = argparse.ArgumentParser(description='Fake frequenteasy (demo only)')
    ap.add_argument('--port', type=int, default=8099)
    ap.add_argument('--api-key', required=True)
    args = ap.parse_args(argv)
    app = create_app(args.api_key)
    for rid, title in DEMO_REWARDS:
        app.add_reward(rid, title)
    for pin, rid, name in DEMO_PINS:
        app.add_canje(pin, rid, name)
    print(f'Fake frequenteasy on http://127.0.0.1:{args.port}', flush=True)
    for pin, rid, name in DEMO_PINS:
        print(f'  PIN {pin}: {name}, {rid}', flush=True)
    logging.getLogger('werkzeug').setLevel(logging.WARNING)
    app.run(host='127.0.0.1', port=args.port, threaded=True)


if __name__ == '__main__':
    main()
