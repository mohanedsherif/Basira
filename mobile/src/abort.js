// A deadline that also covers the BODY of an answer. fetch() resolves when the headers arrive; a
// phone that changes Wi-Fi after that can wait for ever in response.json(), and the loop waiting for
// it (status poller, live preview, OCR worker) would stop without an error. Some fetch
// implementations do not end a body read on abort, so the read is raced against the signal.

export function untilAborted(promise, signal) {
  return new Promise((resolve, reject) => {
    const stop = () => reject(Object.assign(new Error('Aborted'), { name: 'AbortError' }));
    if (signal.aborted) {
      stop();
      promise.catch?.(() => {});
      return;
    }
    signal.addEventListener('abort', stop);
    promise.then(resolve, reject).finally(() => signal.removeEventListener('abort', stop));
  });
}
