from app import TVEmulator
import web_remote

def main():
    tv = TVEmulator()
    web_remote.start(tv)  # self = current TVEmulator instance
    tv.run()

if __name__ == "__main__":
    main()
