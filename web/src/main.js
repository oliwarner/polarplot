import { mount } from "svelte";
import "./app.css";
import App from "./App.svelte";
import { boot } from "./lib/live.svelte.js";

boot().finally(() => mount(App, { target: document.getElementById("app") }));
