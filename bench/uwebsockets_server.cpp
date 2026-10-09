#include <App.h>
#include <thread>
#include <vector>
#include <iostream>
#include <fstream>
#include <sstream>
#include <string>
#include <csignal>
#include <atomic>

int main(int argc, char **argv) {
    int workers = 4;
    int port = 8093;
    std::string root = "public";

    for (int i = 1; i < argc; i++) {
        std::string arg = argv[i];
        if ((arg == "--workers" || arg == "-w") && i + 1 < argc) {
            workers = std::stoi(argv[++i]);
        } else if ((arg == "--port" || arg == "-p") && i + 1 < argc) {
            port = std::stoi(argv[++i]);
        } else if ((arg == "--root" || arg == "-r") && i + 1 < argc) {
            root = argv[++i];
        }
    }

    std::string index_html;
    {
        std::string path = root + "/index.html";
        std::ifstream in(path, std::ios::binary);
        if (in) {
            std::ostringstream ss;
            ss << in.rdbuf();
            index_html = ss.str();
        } else {
            index_html = "<!DOCTYPE html><html><head><title>uWebSockets</title></head><body><h1>Welcome</h1></body></html>\n";
        }
    }

    std::vector<std::thread> threads;
    threads.reserve(workers);

    for (int i = 0; i < workers; i++) {
        threads.emplace_back([port, &index_html, i]() {
            uWS::App()
                .get("/plaintext", [](auto *res, auto * /*req*/) {
                    res->writeHeader("Content-Type", "text/plain")
                       ->end("Hello, World!\n");
                })
                .get("/json", [](auto *res, auto * /*req*/) {
                    res->writeHeader("Content-Type", "application/json")
                       ->end("{\"message\":\"Hello, World!\"}\n");
                })
                .get("/index.html", [&index_html](auto *res, auto * /*req*/) {
                    res->writeHeader("Content-Type", "text/html")
                       ->end(index_html);
                })
                .get("/", [&index_html](auto *res, auto * /*req*/) {
                    res->writeHeader("Content-Type", "text/html")
                       ->end(index_html);
                })
                .listen(port, [port, i](auto *token) {
                    if (token) {
                        std::cout << "uWebSockets worker " << i << " listening on port " << port << std::endl;
                    } else {
                        std::cerr << "uWebSockets worker " << i << " failed to listen on port " << port << std::endl;
                    }
                })
                .run();
        });
    }

    for (auto &t : threads) {
        if (t.joinable()) {
            t.join();
        }
    }

    return 0;
}
