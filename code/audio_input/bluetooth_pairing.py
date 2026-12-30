"""Pairs with a TV over Bluetooth, for ./muter pair. It runs only then, and asks you to confirm the device that made
the request, even if another connects at the same time."""
import asyncio

PAIR_FOR = 180
AGENT = "/org/muter/agent"
BLUEZ = "org.bluez"
OBJECT, NUMBER, STRING = "o", "u", "s"  # D-Bus signatures


async def interface(bus, path, name):
    info = await bus.introspect(BLUEZ, path)
    return bus.get_proxy_object(BLUEZ, path, info).get_interface(name)


def agent(bus, expected, ask, confirmed):
    from dbus_fast import DBusError
    from dbus_fast.service import ServiceInterface, dbus_method

    class Agent(ServiceInterface):
        pending = None
        accepted = None

        async def confirm(self, path, code=""):
            if self.accepted == path:
                return
            reject = DBusError("org.bluez.Error.Rejected", "Not the selected TV")
            if confirmed.done() or self.pending:
                raise reject
            self.pending = asyncio.current_task()
            try:
                device = await interface(bus, path, "org.bluez.Device1")
                address = await device.get_address()
                if expected and address != expected:
                    raise reject
                name = await device.get_alias()
                answer = await ask(f"Pair with {name!r} ({address}){code}? (y/N): ")
                if confirmed.done() or answer.strip().lower() not in ("y", "yes"):
                    raise reject
                self.accepted = path
                confirmed.set_result((device, address))
            except asyncio.CancelledError:
                raise reject from None
            finally:
                self.pending = None

        def cancel_request(self):
            if self.pending:
                self.pending.cancel()

        @dbus_method()
        async def RequestAuthorization(self, device: OBJECT):
            await self.confirm(device)

        @dbus_method()
        async def RequestConfirmation(self, device: OBJECT, passkey: NUMBER):
            await self.confirm(device, f" showing {passkey:06d}")

        @dbus_method()
        async def AuthorizeService(self, device: OBJECT, uuid: STRING):
            await self.confirm(device)

        @dbus_method()
        def Cancel(self):
            self.cancel_request()

        @dbus_method()
        def Release(self):
            self.cancel_request()

    return Agent("org.bluez.Agent1")


async def accept_tv(adapter, confirmed):
    """Allows pairing for a short time. BlueZ has its own timers too, so the Raspberry Pi is hidden again even if this
    command dies."""
    await adapter.set_powered(True)
    pair_timeout = await adapter.get_pairable_timeout()
    visible_timeout = await adapter.get_discoverable_timeout()
    try:
        await adapter.set_pairable_timeout(PAIR_FOR)
        await adapter.set_discoverable_timeout(PAIR_FOR)
        await adapter.set_pairable(True)
        await adapter.set_discoverable(True)
        name = await adapter.get_alias()
        print(f"For {PAIR_FOR} seconds, choose {name!r} in the TV's Bluetooth or sound menu.")
        device, address = await confirmed
        # Returning from the agent only authorizes the request. The TV still has to finish pairing.
        while not await device.get_paired():
            await asyncio.sleep(0.2)
        await device.set_trusted(True)
        return address
    finally:
        try:
            await adapter.set_discoverable(False)
        finally:
            await adapter.set_pairable(False)
        await adapter.set_pairable_timeout(pair_timeout)
        await adapter.set_discoverable_timeout(visible_timeout)


async def pair(expected, ask):
    try:
        from dbus_fast import BusType, DBusFastError
        from dbus_fast.aio import MessageBus
    except ImportError:
        raise OSError('run code/setup-bluetooth.sh or .venv/bin/pip install "dbus-fast>=5,<6"') from None

    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        objects = await interface(bus, "/", "org.freedesktop.DBus.ObjectManager")
        devices = await objects.call_get_managed_objects()
        path = next((p for p, services in devices.items() if "org.bluez.Adapter1" in services), None)
        if not path:
            raise OSError("no Bluetooth adapter found. Check systemctl status bluetooth")
        adapter = await interface(bus, path, "org.bluez.Adapter1")
        manager = await interface(bus, "/org/bluez", "org.bluez.AgentManager1")
        confirmed = asyncio.get_running_loop().create_future()
        handler = agent(bus, expected, ask, confirmed)
        bus.export(AGENT, handler)
        await manager.call_register_agent(AGENT, "NoInputNoOutput")
        await manager.call_request_default_agent(AGENT)
        try:
            return await asyncio.wait_for(accept_tv(adapter, confirmed), PAIR_FOR)
        finally:
            if handler.pending:
                handler.cancel_request()
                await asyncio.gather(handler.pending, return_exceptions=True)
    except TimeoutError:
        raise OSError("no TV paired in time. Run ./muter pair again") from None
    except DBusFastError as error:
        raise OSError(f"BlueZ: {error}. Check code/setup-bluetooth.sh and systemctl status bluetooth") from error
    finally:
        bus.disconnect()  # BlueZ unregisters the agent with its connection
