tls
===

The operating system's trust store, for every HTTPS client otto or a backend
opens. There is one way to trust a certificate: install it in the operating
system. This namespace offers no bundle path, no ``verify=`` setting and no
way to switch verification off. ``os_trust_session`` returns a
``requests.Session`` that verifies against that store and gives every request
a timeout (``DEFAULT_TIMEOUT_SECONDS``, 30 seconds, unless you pass another);
``os_trust_context`` returns the bare ``ssl.SSLContext`` for a client that
takes one directly, such as ``httpx``, ``aiohttp`` or ``urllib``. Backend
authors import from here.

.. rubric:: Example

Call a scheduler's API from a backend, with the OS trust store:

.. code-block:: python

   import urllib.request

   from otto.tls import DEFAULT_TIMEOUT_SECONDS, os_trust_context, os_trust_session

   http = os_trust_session(timeout=10.0)            # every call that names no timeout
   response = http.get("https://cmdb.example.com/api/hosts", timeout=60.0)  # this call only
   response.raise_for_status()

   # The same trust for a client that takes an SSLContext:
   with urllib.request.urlopen(
       "https://cmdb.example.com/health", context=os_trust_context(), timeout=DEFAULT_TIMEOUT_SECONDS
   ) as health:
       print(health.status)

.. rubric:: See also

- :doc:`../extend/https-clients`: when and how a backend uses it, and how to
  trust a private certificate authority.

.. automodule:: otto.tls
   :members: DEFAULT_TIMEOUT_SECONDS, os_trust_context, os_trust_session
