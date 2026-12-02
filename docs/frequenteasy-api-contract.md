# API de frequenteasy para el punto de venta: contrato

Este documento describe las rutas que el punto de venta (POS) del negocio necesita de frequenteasy para aceptar recompensas de lealtad. Pedimos que frequenteasy las ofrezca tal como están aquí. Si cambian los nombres de los campos, el significado debe quedar igual.

## Cómo se usa

Un cliente muestra un PIN de 6 dígitos en la caja. El encargado lo escribe en el POS. El POS busca el PIN en frequenteasy, aplica la recompensa a la cuenta y, cuando la cuenta se cierra, avisa que la recompensa fue consumida. Si la recompensa no se usa al final, el POS la libera para que el cliente la conserve.

Todas las llamadas salen del servidor del POS. Ningún navegador llama a frequenteasy.

## Reglas generales

- **Dirección base:** una por negocio, por ejemplo `https://api.ejemplo.com/pos`. Todas las rutas de abajo cuelgan de esa dirección. El POS exige `https://`.
- **Autenticación:** cada llamada lleva el encabezado `Authorization: Bearer <llave>`. La llave es de un solo negocio y solo ve los datos de ese negocio. Llave desconocida o revocada: respuesta `401`.
- **Formato:** JSON en la petición y en la respuesta (`Content-Type: application/json`).
- **Errores:** siempre un JSON con dos campos. `error` es un código estable en mayúsculas. `message` es un texto corto en español para mostrar a una persona.

  ```json
  { "error": "PIN_NO_ENCONTRADO", "message": "PIN no encontrado." }
  ```

- **Tiempo de espera:** el POS espera como máximo 4 segundos por llamada (conexión y respuesta juntas). Después la da por fallida.
- **Estados de un canje** (siempre en minúsculas): `pendiente`, `aplicado`, `consumido`.
- **Identificadores:** `id` de canje e `id` de recompensa son textos de hasta 64 caracteres. El POS no interpreta su contenido.

## La llave del negocio

El POS solo guarda la llave y la envía. Cómo se crea y se cambia es parte de frequenteasy. Pedimos tres cosas:

1. **Crear la llave desde el panel del negocio.** Un botón en el panel de frequenteasy del negocio (o del superadministrador) crea una llave para ese negocio. La llave se muestra **una sola vez**, al crearla, para copiarla al POS. Después ya no se puede volver a ver; si se pierde, se crea otra.
2. **Revocar y cambiar la llave.** Un botón revoca la llave actual y crea una nueva. Desde ese momento, la llave revocada recibe `401` en todas las rutas. Así el negocio puede cambiarla si cree que alguien la vio, o si cambia de POS. El POS sigue funcionando mientras tanto: guarda los avisos pendientes y los envía cuando el dueño pega la llave nueva.
3. **Guardar solo un hash de la llave.** frequenteasy guarda solo un hash de la llave (por ejemplo SHA-256), como se hace con las contraseñas, nunca el texto de la llave. Si alguien lee la base de datos de frequenteasy, no puede usar la llave. Tampoco debe aparecer en registros (logs) ni en correos.

La llave debe ser larga y aleatoria: de 32 a 500 caracteres, solo letras, números y símbolos visibles del teclado inglés (ASCII), sin espacios ni acentos. El POS no acepta una llave con espacios, con acentos o de más de 500 caracteres.

## Estados y transiciones

```
              aplicar                consumir
 pendiente ------------> aplicado ------------> consumido
     ^                      |
     |       liberar        |
     +----------------------+
```

- `pendiente` pasa a `aplicado` con `aplicar`.
- `aplicado` pasa a `consumido` con `consumir`. Esto ocurre cuando la cuenta del POS se cierra.
- `aplicado` vuelve a `pendiente` con `liberar`. Esto ocurre cuando la recompensa se quita de la cuenta o la cuenta se cancela.
- `consumido` es final. No se puede liberar.
- Solo un canje `pendiente` caduca (por ejemplo a las 04:00, hora de México, configurable por negocio) o se cancela. En ambos casos la recompensa regresa al cliente. Un canje `aplicado` no caduca mientras la cuenta siga abierta.

## 1. Lista de recompensas

El POS la usa para que el dueño ligue cada recompensa con lo que se da en el negocio (un producto, minutos de billar o un descuento).

`GET /recompensas`

Respuesta `200`:

```json
[
  { "id": "rec_01", "titulo": "1 cerveza gratis", "activa": true },
  { "id": "rec_02", "titulo": "30 minutos de billar gratis", "activa": true },
  { "id": "rec_03", "titulo": "Promoción terminada", "activa": false }
]
```

Solo recompensas de lealtad con cliente. Las promociones abiertas (un QR genérico sin cliente) no se incluyen.

## 2. Buscar un canje por PIN

`GET /canjes/por-pin/{pin}`

Ejemplo: `GET /canjes/por-pin/123456`

Respuesta `200`:

```json
{
  "id": "cnj_8841",
  "pin": "123456",
  "estado": "pendiente",
  "cliente": { "nombre": "Cliente Demo" },
  "recompensa": { "id": "rec_01", "titulo": "1 cerveza gratis" },
  "venceEn": "2026-12-03T10:00:00Z",
  "referenciaExterna": null
}
```

- `referenciaExterna` es `null` mientras el canje esté `pendiente`. Cuando está `aplicado` o `consumido`, trae la referencia con la que se aplicó.
- Esta ruta debe devolver el canje también si ya está `aplicado` o `consumido`. El POS la necesita para comprobar si un canje ya está aplicado a la misma cuenta.

Errores:

| Estado | `error` | Cuándo |
|---|---|---|
| 404 | `PIN_NO_ENCONTRADO` | El PIN no existe para este negocio. |
| 429 | `DEMASIADOS_INTENTOS` | Demasiados PIN incorrectos de esta llave en poco tiempo. |
| 401 | (cualquier código) | Llave inválida. |

El límite de intentos debe ser por llave. El POS también limita por su cuenta a 5 PIN incorrectos por usuario cada 10 minutos.

## 3. Aplicar un canje

Reserva la recompensa para una cuenta del POS. `referenciaExterna` es el identificador de la cuenta en el POS.

`POST /canjes/{id}/aplicar`

Petición:

```json
{ "referenciaExterna": "d3b0c0de-6f2a-4a53-9a43-0f1d6a1f5e11" }
```

Respuesta `200`: el canje con `estado: "aplicado"`.

```json
{
  "id": "cnj_8841",
  "pin": "123456",
  "estado": "aplicado",
  "cliente": { "nombre": "Cliente Demo" },
  "recompensa": { "id": "rec_01", "titulo": "1 cerveza gratis" },
  "venceEn": null,
  "referenciaExterna": "d3b0c0de-6f2a-4a53-9a43-0f1d6a1f5e11"
}
```

Idempotencia: si el canje ya está `aplicado` con la misma `referenciaExterna`, responde `200` con el mismo canje y no cambia nada. El POS reintenta esta llamada cuando una respuesta se pierde.

Errores:

| Estado | `error` | Cuándo |
|---|---|---|
| 404 | `CANJE_NO_ENCONTRADO` | El `id` no existe. |
| 409 | `YA_APLICADO` | Ya está `aplicado` con otra `referenciaExterna`. |
| 409 | `NO_PENDIENTE` | Caducó, fue cancelado o ya fue consumido. |
| 401 | (cualquier código) | Llave inválida. |

## 4. Liberar un canje

Devuelve la recompensa al cliente.

`POST /canjes/{id}/liberar` (sin cuerpo)

Respuesta `200`: el canje con `estado: "pendiente"`.

```json
{
  "id": "cnj_8841",
  "pin": "123456",
  "estado": "pendiente",
  "cliente": { "nombre": "Cliente Demo" },
  "recompensa": { "id": "rec_01", "titulo": "1 cerveza gratis" },
  "venceEn": "2026-12-03T10:00:00Z",
  "referenciaExterna": null
}
```

Idempotencia: si el canje ya está `pendiente`, responde `200` y no cambia nada.

Errores:

| Estado | `error` | Cuándo |
|---|---|---|
| 404 | `CANJE_NO_ENCONTRADO` | El `id` no existe. |
| 409 | `YA_CONSUMIDO` | Ya está `consumido`. No se puede liberar. |
| 401 | (cualquier código) | Llave inválida. |

## 5. Consumir un canje

El POS la llama cuando la cuenta se cierra y la recompensa se usó. Esta ruta es una **adición** a la propuesta original: el diagrama de estados tenía "cerrar cuenta, consumido" pero ninguna ruta para hacerlo. Sin ella, un canje aplicado a una cuenta ya cerrada quedaría `aplicado` para siempre.

`POST /canjes/{id}/consumir` (sin cuerpo)

Respuesta `200`: el canje con `estado: "consumido"`.

```json
{
  "id": "cnj_8841",
  "pin": "123456",
  "estado": "consumido",
  "cliente": { "nombre": "Cliente Demo" },
  "recompensa": { "id": "rec_01", "titulo": "1 cerveza gratis" },
  "venceEn": null,
  "referenciaExterna": "d3b0c0de-6f2a-4a53-9a43-0f1d6a1f5e11"
}
```

Idempotencia: si el canje ya está `consumido`, responde `200` y no cambia nada.

Errores:

| Estado | `error` | Cuándo |
|---|---|---|
| 404 | `CANJE_NO_ENCONTRADO` | El `id` no existe. |
| 409 | `NO_APLICADO` | Está `pendiente`: nadie lo aplicó. |
| 401 | (cualquier código) | Llave inválida. |

## Resumen de errores

| Estado | `error` | Significado |
|---|---|---|
| 401 | (cualquiera) | Llave desconocida o revocada. |
| 404 | `PIN_NO_ENCONTRADO` | El PIN no existe. |
| 404 | `CANJE_NO_ENCONTRADO` | El canje no existe. |
| 409 | `YA_APLICADO` | Aplicado a otra `referenciaExterna`. |
| 409 | `NO_PENDIENTE` | Caducado, cancelado o consumido; no se puede aplicar. |
| 409 | `NO_APLICADO` | No se puede consumir un canje `pendiente`. |
| 409 | `YA_CONSUMIDO` | No se puede liberar un canje `consumido`. |
| 429 | `DEMASIADOS_INTENTOS` | Demasiados PIN incorrectos. |
| 5xx | (cualquiera) | Falla de frequenteasy. |

## Qué hace el POS con cada respuesta

Esto indica qué cosas importan para el POS.

**Mientras el encargado está en la caja (buscar y aplicar):**

- `404 PIN_NO_ENCONTRADO`: el POS muestra "PIN no encontrado". No hay reintento.
- `409 YA_APLICADO` o `409 NO_PENDIENTE`: el POS rechaza la recompensa y lo dice al encargado. No hay reintento.
- `401`, `403` o `429`: el POS muestra el error al encargado. No hay reintento automático en este momento.
- Error `5xx`, tiempo agotado (más de 4 s), conexión caída o una respuesta que no es JSON: el POS lo trata como "frequenteasy no responde". Una cuenta nunca se bloquea por esto. Un encargado puede aplicar la recompensa "sin confirmar". El POS la confirma después con las rutas 2, 3 y 5.
- Si `aplicar` agota el tiempo, el POS vuelve a buscar el PIN. Solo si el canje aparece `aplicado` con la referencia de esa cuenta, llama a `liberar`. Ante cualquier duda, no libera.

**En segundo plano (consumir, liberar y confirmar):**

El POS guarda cada aviso en una cola y lo envía cada minuto. Una falla nunca afecta la cuenta.

- Error `5xx`, tiempo agotado o conexión caída: se reintenta. El primer envío sale en la siguiente vuelta de la cola (cada minuto). Después de cada falla la espera crece: 2, 4, 8, 16, 32 y 60 minutos, y después se mantiene en 60 minutos. No se rinde.
- `401` o `403`: se reintenta igual. Cuando el negocio corrija la llave, la cola se vacía sola. El dueño ve el aviso "frequenteasy rechaza la llave".
- `429` o `DEMASIADOS_INTENTOS`: se reintenta con la misma espera.
- `consumir` rechazado con otro `4xx` (por ejemplo `404` o `409 NO_APLICADO`): el POS no reintenta. Deja la recompensa en la lista "Recompensas por revisar" del dueño con el código recibido. El descuento que ya se dio en la cuenta se queda.
- `liberar` rechazado con otro `4xx` (por ejemplo `409 YA_CONSUMIDO`): el POS no reintenta. La recompensa ya se quitó de la cuenta, y el caso pasa a la lista del dueño.
- Confirmar una recompensa aplicada sin conexión: el POS busca el PIN (ruta 2). Si la recompensa del PIN no es la que el encargado eligió, o si el canje ya está `aplicado` a otra cuenta, no lo aplica y el caso va a la lista del dueño. Si el canje está `pendiente`, lo aplica (ruta 3). Si la cuenta ya cerró, después lo consume (ruta 5). Si el canje ya aparece `aplicado` o `consumido` con la referencia de esa misma cuenta, lo da por confirmado.

## Lo que el POS espera de frequenteasy

- Los tres cambios de estado (`aplicar`, `liberar`, `consumir`) son idempotentes como se describe arriba. El POS puede repetirlos sin riesgo.
- `por-pin` devuelve el canje en cualquier estado, con `referenciaExterna`.
- Una recompensa aplicada no caduca mientras la cuenta esté abierta.
- Los códigos de error de este documento no cambian. El POS decide con el estado HTTP y el código, no con el texto de `message`.
