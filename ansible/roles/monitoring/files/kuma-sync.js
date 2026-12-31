// Create or update the Uptime Kuma account, Discord notification and monitors. Kuma has no configuration file: this
// uses the same Socket.IO API as its web page. Run by ansible in the container, the JSON configuration is on stdin.
// Prints one line per change. Monitors are matched by name, the ones created by hand are left untouched.
const { isDeepStrictEqual } = require("node:util");
const { io } = require("socket.io-client");

const TIMEOUT = 120000;
const NOTIFICATION = "Discord";

// Fields that Kuma requires when a monitor is created
const NEW_MONITOR = { conditions: [], kafkaProducerBrokers: [], kafkaProducerSaslOptions: {}, rabbitmqNodes: [] };

async function main() {
    const config = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
    const { socket, needSetup } = await connect();
    const received = (event) => new Promise((resolve) => socket.once(event, resolve));
    const call = async (event, ...args) => {
        const answer = await socket.timeout(30000).emitWithAck(event, ...args);
        if (!answer.ok) {
            throw new Error(`${event}: ${answer.msg}`);
        }
        return answer;
    };

    if (needSetup) {
        await call("setup", config.username, config.password);
        console.log("created account");
    }

    // Sent by the server right after the login
    const lists = Promise.all([received("notificationList"), received("monitorList")]);
    await call("login", { username: config.username, password: config.password, token: "" });
    const [notifications, monitors] = await lists;

    const wantedNotification = {
        name: NOTIFICATION,
        type: "discord",
        isDefault: true,
        discordUsername: "Uptime Kuma",
        discordWebhookUrl: config.discordWebhook,
    };
    const notification = notifications.find((n) => n.name === NOTIFICATION);
    let notificationID = notification?.id;
    if (!notification || differs(JSON.parse(notification.config), wantedNotification)) {
        ({ id: notificationID } = await call("addNotification", wantedNotification, notificationID ?? null));
        console.log("saved notification");
    }

    for (const wanted of config.monitors) {
        const existing = Object.values(monitors).find((m) => m.name === wanted.name);
        const notificationIDList = { ...existing?.notificationIDList, [notificationID]: true };
        if (!existing) {
            await call("add", { ...NEW_MONITOR, ...wanted, notificationIDList });
            console.log(`created monitor ${wanted.name}`);
        } else if (differs(existing, { ...wanted, notificationIDList })) {
            await call("editMonitor", { ...existing, ...wanted, notificationIDList });
            console.log(`updated monitor ${wanted.name}`);
        }
    }
}

// At its first start, Kuma accepts connections before it is able to answer them: connect again until it does
async function connect() {
    for (;;) {
        const socket = io(process.env.KUMA_URL || "http://127.0.0.1:3001", { transports: ["websocket"], forceNew: true });
        try {
            return { socket, needSetup: await socket.timeout(5000).emitWithAck("needSetup") };
        } catch {
            socket.close();
        }
    }
}

function differs(existing, wanted) {
    return Object.keys(wanted).some((key) => !isDeepStrictEqual(existing[key], wanted[key]));
}

setTimeout(() => fail(new Error("no answer from Uptime Kuma")), TIMEOUT).unref();
main().then(() => process.exit(0), fail);

function fail(error) {
    console.error(error.message);
    process.exit(1);
}
